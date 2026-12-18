#!/usr/bin/env python3
"""Event-driven OSC 7501 -> tmux pane options. No output is persisted.

Uses tmux's single pipe-pane slot; install never replaces an existing pipe.
Reports are terminal metadata, not authenticated evidence or authorization.
Only root reports are shown; child record IDs cannot overwrite pane state.
"""

import fnmatch
import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

SOCKET = os.environ.get("TMUX", "").split(",", 1)[0]

VTABS = os.path.expanduser("~/.tmux/vtabs.py")
STATES = {"idle", "working", "waiting", "done", "blocked", "error", "clear"}
VTABS_STARTS = ("exec python3 *vtabs.py * render", "exec *vtabs-pane* *vtabs.py *")

# Tiny C watcher binary compiled once and cached under $XDG_CACHE_HOME/tmux-agent-status/.
# One blocked stdin reader per tmux pane: scanning bytes in C costs ~0.5-0.9 MB physical
# RAM per pane instead of ~9-10 MB for a Python 3.12 interpreter, while keeping identical
# OSC 7501 / 133;A parsing and tmux option updates. Falls back to pure Python if no C
# compiler is available or AGENT_STATUS_NO_SHIM=1 is set.
WATCH_SHIM_C = r"""
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static const char *g_tmux_bin = "tmux";
static char g_default_vtabs[1024] = {0};
static const char *g_vtabs_path = NULL;
static const char *g_pane = NULL;
static const char *g_socket = NULL;
static int g_cleared = 0;

static long long mono_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
    return (long long)ts.tv_sec * 1000LL + (long long)(ts.tv_nsec / 1000000L);
}

static int is_valid_pane(const char *s) {
    if (!s || s[0] != '%' || !isdigit((unsigned char)s[1])) return 0;
    size_t n = 1;
    while (s[n]) {
        if (!isdigit((unsigned char)s[n]) || n >= 31) return 0;
        n++;
    }
    return 1;
}

static int is_all_digits(const char *s) {
    if (!s || !s[0]) return 0;
    for (const char *p = s; *p; p++) {
        if (!isdigit((unsigned char)*p)) return 0;
    }
    return 1;
}

static void trim_ws(char *s) {
    size_t len = strlen(s);
    while (len > 0 && isspace((unsigned char)s[len - 1])) s[--len] = '\0';
    size_t start = 0;
    while (s[start] && isspace((unsigned char)s[start])) start++;
    if (start > 0) memmove(s, s + start, len - start + 1);
}

/* Shell single-quote src for tmux run-shell (escapes '#' as '##' for format expansion). */
static int sh_quote_tmux(const char *src, char *dst, size_t cap) {
    size_t j = 0;
    if (cap < 3) return 0;
    dst[j++] = '\'';
    for (const char *p = src; *p; p++) {
        if (*p == '\'') {
            if (j + 4 >= cap) return 0;
            memcpy(dst + j, "'\\''", 4);
            j += 4;
        } else if (*p == '#') {
            if (j + 2 >= cap) return 0;
            dst[j++] = '#';
            dst[j++] = '#';
        } else {
            if (j + 1 >= cap) return 0;
            dst[j++] = *p;
        }
    }
    if (j + 2 > cap) return 0;
    dst[j++] = '\'';
    dst[j] = '\0';
    return 1;
}

/* Spawn tmux_bin with a 2s wall timeout; optionally capture trimmed stdout. */
static int run_tmux(char *const argv[], char *out, size_t out_cap) {
    if (out && out_cap > 0) out[0] = '\0';
    int pfd[2] = { -1, -1 };
    if (out && out_cap > 0) {
        if (pipe(pfd) != 0) return -1;
        int fl = fcntl(pfd[0], F_GETFL, 0);
        if (fl >= 0) fcntl(pfd[0], F_SETFL, fl | O_NONBLOCK);
        fcntl(pfd[0], F_SETFD, FD_CLOEXEC);
        fcntl(pfd[1], F_SETFD, FD_CLOEXEC);
    }

    pid_t pid = fork();
    if (pid < 0) {
        if (pfd[0] >= 0) close(pfd[0]);
        if (pfd[1] >= 0) close(pfd[1]);
        return -1;
    }
    if (pid == 0) {
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, 0);
            if (pfd[1] < 0) dup2(devnull, 1);
            dup2(devnull, 2);
            if (devnull > 2) close(devnull);
        }
        if (pfd[1] >= 0) {
            dup2(pfd[1], 1);
            close(pfd[0]);
            close(pfd[1]);
        }
        execvp(g_tmux_bin, argv);
        _exit(127);
    }

    if (pfd[1] >= 0) close(pfd[1]);

    size_t got = 0;
    int status = 0;
    int exited = 0;
    long long deadline = mono_ms() + 2000;

    while (!exited || pfd[0] >= 0) {
        if (pfd[0] >= 0) {
            char tmp[256];
            ssize_t r = read(pfd[0], tmp, sizeof(tmp));
            if (r > 0) {
                if (out && got + 1 < out_cap) {
                    size_t take = (size_t)r;
                    if (take > out_cap - 1 - got) take = out_cap - 1 - got;
                    memcpy(out + got, tmp, take);
                    got += take;
                    out[got] = '\0';
                }
                continue;
            }
            if (r == 0 || (r < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) {
                close(pfd[0]);
                pfd[0] = -1;
            }
        }
        if (!exited) {
            pid_t w = waitpid(pid, &status, WNOHANG);
            if (w == pid) {
                exited = 1;
                if (pfd[0] < 0) break;
                continue;
            }
            if (w < 0 && errno != EINTR) {
                exited = 1;
                break;
            }
        }
        long long rem = deadline - mono_ms();
        if (rem <= 0) {
            if (!exited) {
                kill(pid, SIGKILL);
                while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
                exited = 1;
            }
            break;
        }
        int wait_ms = rem > 25 ? 25 : (int)rem;
        if (pfd[0] >= 0) {
            struct pollfd pf = { .fd = pfd[0], .events = POLLIN, .revents = 0 };
            poll(&pf, 1, wait_ms);
        } else {
            struct timespec req = { 0, (long)wait_ms * 1000000L };
            nanosleep(&req, NULL);
        }
    }

    if (pfd[0] >= 0) close(pfd[0]);
    if (out && out_cap > 0) trim_ws(out);
    if (!exited) return -1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

static void report_state(const char *state) {
    if (strcmp(state, "clear") == 0) {
        /* A topic can be set outside OSC between two prompts. */
        if (g_cleared) {
            char *unset[] = {
                (char *)g_tmux_bin, "-S", (char *)g_socket,
                "set-option", "-pu", "-t", (char *)g_pane, "@agent-topic", NULL
            };
            run_tmux(unset, NULL, 0);
            return;
        }
        g_cleared = 1;
        char *argv[] = {
            (char *)g_tmux_bin, "-S", (char *)g_socket,
            "set-option", "-pu", "-t", (char *)g_pane, "@agent-state", ";",
            "set-option", "-pu", "-t", (char *)g_pane, "@agent-state-since", ";",
            "set-option", "-pu", "-t", (char *)g_pane, "@agent-topic", ";",
            "set-option", "-pu", "-t", (char *)g_pane, "@agent-harness",
            NULL
        };
        run_tmux(argv, NULL, 0);
    } else {
        g_cleared = 0;
        long long now = (long long)time(NULL);
        char since_fmt[256];
        snprintf(
            since_fmt, sizeof(since_fmt),
            "#{?#{&&:#{==:#{@agent-state},%s},#{@agent-state-since}},#{@agent-state-since},%lld}",
            state, now
        );
        char *argv[] = {
            (char *)g_tmux_bin, "-S", (char *)g_socket,
            "set-option", "-pF", "-t", (char *)g_pane, "@agent-state-since", since_fmt, ";",
            "set-option", "-p", "-t", (char *)g_pane, "@agent-state", (char *)state, ";",
            "set-option", "-p", "-t", (char *)g_pane, "@agent-harness", "gptme",
            NULL
        };
        run_tmux(argv, NULL, 0);

        if (g_vtabs_path && g_vtabs_path[0] && access(g_vtabs_path, F_OK) == 0) {
            char qvtabs[1024];
            if (sh_quote_tmux(g_vtabs_path, qvtabs, sizeof(qvtabs))) {
                if (strcmp(state, "done") == 0 || strcmp(state, "blocked") == 0 ||
                    strcmp(state, "error") == 0) {
                    char cmd[1200];
                    snprintf(cmd, sizeof(cmd), "python3 %s #{q:socket_path} seen", qvtabs);
                    char *vargv[] = {
                        (char *)g_tmux_bin, "-S", (char *)g_socket,
                        "run-shell", "-b", cmd, NULL
                    };
                    run_tmux(vargv, NULL, 0);
                } else if (strcmp(state, "waiting") == 0) {
                    char since[64] = {0};
                    char raw[64] = {0};
                    char *sargv[] = {
                        (char *)g_tmux_bin, "-S", (char *)g_socket,
                        "display", "-p", "-t", (char *)g_pane, "#{@agent-state-since}", NULL
                    };
                    run_tmux(sargv, since, sizeof(since));
                    char *margv[] = {
                        (char *)g_tmux_bin, "-S", (char *)g_socket,
                        "show-options", "-gqv", "@vtabs-waiting-max", NULL
                    };
                    run_tmux(margv, raw, sizeof(raw));
                    if (is_all_digits(since)) {
                        const char *max_s = is_all_digits(raw) ? raw : "600";
                        char cmd[1280];
                        snprintf(
                            cmd, sizeof(cmd),
                            "sleep %s && python3 %s #{q:socket_path} expire %s %s",
                            max_s, qvtabs, g_pane, since
                        );
                        char *vargv[] = {
                            (char *)g_tmux_bin, "-S", (char *)g_socket,
                            "run-shell", "-b", cmd, NULL
                        };
                        run_tmux(vargv, NULL, 0);
                    }
                }
            }
        }
    }

    char *rargv[] = {
        (char *)g_tmux_bin, "-S", (char *)g_socket,
        "refresh-client", "-S", NULL
    };
    run_tmux(rargv, NULL, 0);
}

static const char *match_state(const unsigned char *s, size_t n) {
    static const char *const k_states[] = {
        "idle", "working", "waiting", "done", "blocked", "error", "clear"
    };
    for (size_t i = 0; i < sizeof(k_states) / sizeof(k_states[0]); i++) {
        size_t sl = strlen(k_states[i]);
        if (n == sl && memcmp(s, k_states[i], sl) == 0) return k_states[i];
    }
    return NULL;
}

static void parse_payload(const unsigned char *p, size_t plen) {
    if ((plen == 5 && memcmp(p, "133;A", 5) == 0) ||
        (plen >= 6 && memcmp(p, "133;A;", 6) == 0)) {
        report_state("clear");
        return;
    }
    if (plen < 5 || memcmp(p, "7501;", 5) != 0) return;

    const unsigned char *body = p + 5;
    size_t blen = plen - 5;
    for (size_t i = 0; i < blen; i++) {
        if (body[i] >= 128) return;
    }

    const unsigned char *state_val = NULL;
    size_t state_len = 0;
    int has_id = 0;

    size_t pos = 0;
    for (;;) {
        const unsigned char *colon = memchr(body + pos, ':', blen - pos);
        size_t end = colon ? (size_t)(colon - body) : blen;
        size_t part_len = end - pos;
        const unsigned char *part = body + pos;
        const unsigned char *eq = memchr(part, '=', part_len);
        if (!eq) return;
        size_t klen = (size_t)(eq - part);
        const unsigned char *val = eq + 1;
        size_t vlen = part_len - klen - 1;
        if (klen == 5 && memcmp(part, "state", 5) == 0) {
            state_val = val;
            state_len = vlen;
        } else if (klen == 2 && memcmp(part, "id", 2) == 0) {
            has_id = vlen > 0;
        }
        if (!colon) break;
        pos = end + 1;
    }

    if (has_id || !state_val) return;
    const char *matched = match_state(state_val, state_len);
    if (matched) report_state(matched);
}

typedef struct {
    int in_osc;
    int escape;
    size_t len;
    unsigned char buf[4096];
} Parser;

static void parser_feed(Parser *st, const unsigned char *data, size_t n) {
    size_t i = 0;
    while (i < n) {
        if (!st->in_osc) {
            if (st->escape) {
                st->escape = 0;
                if (data[i] == 93) {
                    st->in_osc = 1;
                    st->len = 0;
                    i++;
                    continue;
                }
            }
            const unsigned char *esc = memchr(data + i, 27, n - i);
            if (!esc) return;
            size_t pos = (size_t)(esc - data);
            if (pos + 1 >= n) {
                st->escape = 1;
                return;
            }
            if (data[pos + 1] == 93) {
                st->in_osc = 1;
                st->len = 0;
                i = pos + 2;
                continue;
            }
            i = pos + 1;
            continue;
        }

        while (i < n) {
            unsigned char byte = data[i++];
            if (byte == 7 || (st->escape && byte == 92)) {
                size_t plen = (byte == 92 && st->len > 0) ? (st->len - 1) : st->len;
                st->in_osc = 0;
                st->escape = 0;
                st->len = 0;
                parse_payload(st->buf, plen);
                break;
            }
            if (byte == 24 || byte == 26 || st->len >= sizeof(st->buf)) {
                st->in_osc = 0;
                st->escape = 0;
                st->len = 0;
                break;
            }
            st->buf[st->len++] = byte;
            st->escape = (byte == 27);
        }
    }
}

int main(int argc, char **argv) {
    const char *home = getenv("HOME");
    if (home && home[0]) {
        snprintf(g_default_vtabs, sizeof(g_default_vtabs), "%s/.tmux/vtabs.py", home);
        g_vtabs_path = g_default_vtabs;
    }

    int i = 1;
    while (i < argc) {
        if (strcmp(argv[i], "--probe") == 0) {
            return 0;
        } else if (strcmp(argv[i], "--tmux") == 0 && i + 1 < argc) {
            g_tmux_bin = argv[i + 1];
            i += 2;
        } else if (strcmp(argv[i], "--vtabs") == 0 && i + 1 < argc) {
            g_vtabs_path = argv[i + 1];
            i += 2;
        } else if (strcmp(argv[i], "--watch") == 0 && i + 2 < argc) {
            g_pane = argv[i + 1];
            g_socket = argv[i + 2];
            i += 3;
        } else {
            return 2;
        }
    }

    if (!is_valid_pane(g_pane) || !g_socket || !g_socket[0]) return 2;

    signal(SIGPIPE, SIG_IGN);

    Parser parser;
    memset(&parser, 0, sizeof(parser));
    unsigned char buf[8192];

    for (;;) {
        ssize_t r = read(0, buf, sizeof(buf));
        if (r > 0) {
            parser_feed(&parser, buf, (size_t)r);
        } else if (r == 0) {
            break;
        } else if (errno != EINTR) {
            break;
        }
    }

    report_state("clear");
    return 0;
}
"""
_WATCH_SHIM_HASH = hashlib.sha1(WATCH_SHIM_C.encode()).hexdigest()[:10]


def cache_dir():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "tmux-agent-status"


_SHIM_FAIL_TTL = 86400  # seconds before retrying a failed cc build for the same hash


def watch_shim_path():
    """Compile and cache the tiny C watcher once per cache_dir; None if no cc."""
    if os.environ.get("AGENT_STATUS_NO_SHIM") == "1":
        return None
    directory = cache_dir()
    binary = directory / f"agent-status-watch-{_WATCH_SHIM_HASH}"
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary
    failed = directory / f"agent-status-watch-{_WATCH_SHIM_HASH}.failed"
    try:
        if failed.is_file() and (time.time() - failed.stat().st_mtime) < _SHIM_FAIL_TTL:
            return None
    except OSError:
        pass
    cc = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    if not cc:
        return None
    src = directory / f"agent-status-watch-{_WATCH_SHIM_HASH}.{os.getpid()}.c"
    tmp = directory / f"agent-status-watch-{_WATCH_SHIM_HASH}.{os.getpid()}.tmp"
    replaced = False
    try:
        directory.mkdir(parents=True, exist_ok=True)
        src.write_text(WATCH_SHIM_C)
        res = subprocess.run(
            [cc, "-O2", "-o", str(tmp), str(src)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if res.returncode != 0:
            try:
                failed.write_text(res.stderr[:512])
            except OSError:
                pass
            return None
        os.chmod(tmp, 0o755)
        probe = subprocess.run(
            [str(tmp), "--probe"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if probe.returncode != 0:
            try:
                failed.write_text(f"probe rc={probe.returncode}")
            except OSError:
                pass
            return None
        os.replace(tmp, binary)
        replaced = True
        failed.unlink(missing_ok=True)
        for old in directory.glob("agent-status-watch-*"):
            if old != binary and not old.name.endswith((".c", ".tmp")):
                old.unlink(missing_ok=True)
        return binary
    except (OSError, subprocess.TimeoutExpired) as exc:
        try:
            failed.write_text(str(exc)[:512])
        except OSError:
            pass
        return None
    finally:
        src.unlink(missing_ok=True)
        if not replaced:
            tmp.unlink(missing_ok=True)


def _sh_double_quoted(text):
    """Escape text for inside shell double quotes inside tmux single quotes."""
    for ch in ("\\", '"', "$", "`"):
        text = text.replace(ch, "\\" + ch)
    return text.replace("#", "##")


def _tmux_quote(text):
    """Quote for tmux's command parser (double quotes)."""
    for ch in ('\\', '"', "$"):
        text = text.replace(ch, "\\" + ch)
    return f'"{text}"'


def _pipe_command(pane, shim=None):
    """Build the tmux `pipe-pane` command string for `pane`."""
    # q: shell-escapes the path when pipe-pane expands it, so spaces or
    # metacharacters stay one literal argument.
    if shim is not None:
        args = (str(shim), TMUX_BIN, VTABS)
        if all("'" not in a for a in args):
            q_shim, q_tmux, q_vtabs = (_sh_double_quoted(a) for a in args)
            return (
                f"pipe-pane -t {pane} "
                f'\'exec "{q_shim}" --tmux "{q_tmux}" --vtabs "{q_vtabs}" '
                f"--watch %{pane} #{{q:socket_path}}'"
            )
        cmd = (
            "exec "
            + " ".join(
                shlex.quote(a).replace("#", "##")
                for a in (str(shim), "--tmux", TMUX_BIN, "--vtabs", VTABS)
            )
            + f" --watch %{pane} #{{q:socket_path}}"
        )
        return f"pipe-pane -t {pane} {_tmux_quote(cmd)}"
    return (
        f"pipe-pane -t {pane} "
        f'\'exec python3 "$HOME/.tmux/agent-status.py" --watch %{pane} #{{q:socket_path}}\''
    )


def _find_tmux():
    """Find the real tmux binary, bypassing our shell wrapper when present."""
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        cand = os.path.join(d, "tmux")
        if not (os.path.isfile(cand) and os.access(cand, os.X_OK)):
            continue
        try:
            with open(cand, "rb") as f:
                head = f.read(4096)
            if head.startswith(b"#!") and (b"TMUX_STASH" in head or b"tmux wrapper" in head):
                continue
        except OSError:
            continue
        return cand
    return "tmux"


TMUX_BIN = _find_tmux()


def _is_vtabs_start(start):
    if len(start) > 1 and start[0] == start[-1] == '"':
        start = start[1:-1]
    return any(fnmatch.fnmatchcase(start, pat) for pat in VTABS_STARTS)


class Parser:
    """Bounded OSC parser accepting BEL and ST, including split reads."""

    def __init__(self, report):
        self.report = report
        self.buffer = None
        self.escape = False

    def feed(self, data):
        n = len(data)
        i = 0
        while i < n:
            if self.buffer is None:
                if self.escape:
                    self.escape = False
                    if data[i] == 93:  # ]
                        self.buffer = bytearray()
                        i += 1
                        continue
                # Fast-path in C: skip directly to the next ESC ] sequence.
                pos = data.find(b"\x1b]", i)
                if pos == -1:
                    self.escape = data[-1] == 27
                    return
                self.buffer = bytearray()
                i = pos + 2
                continue

            # Inside an OSC payload: scan in C for terminators / aborts / ESC.
            buf = self.buffer
            while i < n:
                byte = data[i]
                i += 1
                if byte == 7 or (self.escape and byte == 92):
                    payload = bytes(buf[:-1] if byte == 92 else buf)
                    self.buffer = None
                    self.escape = False
                    self.parse(payload)
                    break
                if byte in (24, 26) or len(buf) >= 4096:
                    self.buffer = None
                    self.escape = False
                    break
                buf.append(byte)
                self.escape = byte == 27

    def parse(self, payload):
        if payload == b"133;A" or payload.startswith(b"133;A;"):
            # Shell prompt: clear state after an agent crashes/is killed.
            self.report("clear")
            return
        if not payload.startswith(b"7501;"):
            return
        try:
            fields = dict(
                part.split("=", 1) for part in payload[5:].decode("ascii").split(":")
            )
        except (ValueError, UnicodeDecodeError):
            return
        state = fields.get("state")
        if state in STATES and not fields.get("id"):
            self.report(state)


def tmux(*args):
    return subprocess.run(
        [TMUX_BIN, "-S", SOCKET, *args],
        capture_output=True,
        text=True,
        timeout=2,
        check=False,
    )


def set_state(pane, state, now=None):
    """tmux args setting @agent-state and, on a change, @agent-state-since.

    The epoch is kept across repeats (Claude Code reports "working" after
    every tool call), so it marks when the pane entered this state. One tmux
    invocation: the -F format reads the old state before it is replaced.
    Keep in sync with ~/.claude/scripts/tmux-agent-status.sh.
    """
    now = int(time.time()) if now is None else now
    keep = f"#{{&&:#{{==:#{{@agent-state}},{state}}},#{{@agent-state-since}}}}"
    since = f"#{{?{keep},#{{@agent-state-since}},{now}}}"
    return (
        "set-option", "-pF", "-t", pane, "@agent-state-since", since, ";",
        "set-option", "-p", "-t", pane, "@agent-state", state,
    )  # fmt: skip


def reporter(pane):
    # Every agent report is applied, even a repeat: the pane option can be
    # unset externally (the README's manual clear), so our last write is not
    # proof of tmux's current state. Only redundant clears are skipped, since
    # shell prompt markers send one per prompt and an unset is idempotent.
    # Start uncleared so the first prompt also drops any leftover state.
    cleared = False

    def report(state):
        nonlocal cleared
        if state == "clear":
            if cleared:
                # A statusless TUI can get a topic between shell prompts.
                tmux("set-option", "-pu", "-t", pane, "@agent-topic")
                return
            cleared = True
            tmux(
                "set-option", "-pu", "-t", pane, "@agent-state", ";",
                "set-option", "-pu", "-t", pane, "@agent-state-since", ";",
                "set-option", "-pu", "-t", pane, "@agent-topic", ";",
                "set-option", "-pu", "-t", pane, "@agent-harness",
            )  # fmt: skip
        else:
            cleared = False
            # OSC 7501 is gptme's report (vtabs marks the window with it;
            # the other agents are told apart by their process name).
            tmux(*set_state(pane, state), ";", "set-option", "-p", "-t", pane, "@agent-harness", "gptme")
            if state in ("done", "blocked", "error") and os.path.exists(VTABS):
                # Finished while watched: vtabs marks it seen at once (dim +).
                tmux("run-shell", "-b", 'python3 "$HOME/.tmux/vtabs.py" #{q:socket_path} seen')
            elif state == "waiting" and os.path.exists(VTABS):
                # Same timer as the Claude Code hook: vtabs.py expire.
                since = tmux("display", "-p", "-t", pane, "#{@agent-state-since}").stdout.strip()
                raw = tmux("show-options", "-gqv", "@vtabs-waiting-max").stdout.strip()
                if since.isdigit():
                    tmux(
                        "run-shell", "-b",
                        f"sleep {raw if raw.isdigit() else 600} && python3 \"$HOME/.tmux/vtabs.py\""
                        f" #{{q:socket_path}} expire {pane} {since}",
                    )  # fmt: skip
        tmux("refresh-client", "-S")

    return report


def watch(pane):
    report = reporter(pane)
    parser = Parser(report)
    try:
        while data := os.read(0, 8192):
            parser.feed(data)
    finally:
        report("clear")


def install():
    # Conditional runs in tmux's command queue: no check/install race.
    # -o alone TOGGLES an existing pipe off, so never use it here.
    # Skip vtabs sidebar panes: they never emit OSC 7501/133 and repainting
    # them through pipe-pane wastes a process per window.
    result = tmux(
        "list-panes",
        "-a",
        "-F",
        "#{pane_id}:#{pane_pipe}:#{@vtabs}:#{pane_start_command}",
    )
    if result.returncode:
        raise SystemExit(result.stderr)
    to_pipe = []
    for line in result.stdout.splitlines():
        parts = line.split(":", 3)
        pane = parts[0]
        piped = parts[1] if len(parts) > 1 else ""
        vtabs_flag = parts[2] if len(parts) > 2 else ""
        start_cmd = parts[3] if len(parts) > 3 else ""
        if vtabs_flag == "1" or _is_vtabs_start(start_cmd):
            continue
        if re.fullmatch(r"%\d+", pane) and piped == "0":
            to_pipe.append(pane)
    if not to_pipe:
        return
    shim = watch_shim_path()
    for pane in to_pipe:
        tmux(
            "if-shell",
            "-F",
            "-t",
            pane,
            "#{==:#{pane_pipe},0}",
            _pipe_command(pane, shim),
        )


if __name__ == "__main__":
    if (
        len(sys.argv) == 4
        and sys.argv[1] == "--watch"
        and re.fullmatch(r"%\d+", sys.argv[2])
    ):
        SOCKET = sys.argv[3]
        shim = watch_shim_path()
        if shim is not None:
            try:
                os.execv(
                    str(shim),
                    [
                        str(shim),
                        "--tmux",
                        TMUX_BIN,
                        "--vtabs",
                        VTABS,
                        "--watch",
                        sys.argv[2],
                        SOCKET,
                    ],
                )
            except OSError:
                pass
        watch(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--install":
        SOCKET = sys.argv[2]
        install()
    else:
        raise SystemExit(
            "usage: agent-status.py --install SOCKET | --watch %PANE SOCKET"
        )
