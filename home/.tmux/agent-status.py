#!/usr/bin/env python3
"""Event-driven OSC 7501 -> tmux pane options. No output is persisted.

Uses tmux's single pipe-pane slot; install never replaces an existing pipe.
Reports are terminal metadata, not authenticated evidence or authorization.
Only root reports are shown; child record IDs cannot overwrite pane state.
"""

import fnmatch
import os
import re
import subprocess
import sys
import time

SOCKET = os.environ.get("TMUX", "").split(",", 1)[0]

VTABS = os.path.expanduser("~/.tmux/vtabs.py")
STATES = {"idle", "working", "waiting", "done", "blocked", "error", "clear"}
VTABS_STARTS = ("exec python3 *vtabs.py * render", "exec *vtabs-pane* *vtabs.py *")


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
                return
            cleared = True
            tmux(
                "set-option", "-pu", "-t", pane, "@agent-state", ";",
                "set-option", "-pu", "-t", pane, "@agent-state-since", ";",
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
    # them through pipe-pane wastes a Python process per window.
    result = tmux(
        "list-panes",
        "-a",
        "-F",
        "#{pane_id}:#{pane_pipe}:#{@vtabs}:#{pane_start_command}",
    )
    if result.returncode:
        raise SystemExit(result.stderr)
    for line in result.stdout.splitlines():
        parts = line.split(":", 3)
        pane = parts[0]
        piped = parts[1] if len(parts) > 1 else ""
        vtabs_flag = parts[2] if len(parts) > 2 else ""
        start_cmd = parts[3] if len(parts) > 3 else ""
        if vtabs_flag == "1" or _is_vtabs_start(start_cmd):
            continue
        if re.fullmatch(r"%\d+", pane) and piped == "0":
            tmux(
                "if-shell",
                "-F",
                "-t",
                pane,
                "#{==:#{pane_pipe},0}",
                # q: shell-escapes the path when pipe-pane expands it, so
                # spaces or metacharacters stay one literal argument.
                f"pipe-pane -t {pane} "
                f'\'python3 "$HOME/.tmux/agent-status.py" --watch %{pane} #{{q:socket_path}}\'',
            )


if __name__ == "__main__":
    if (
        len(sys.argv) == 4
        and sys.argv[1] == "--watch"
        and re.fullmatch(r"%\d+", sys.argv[2])
    ):
        SOCKET = sys.argv[3]
        watch(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--install":
        SOCKET = sys.argv[2]
        install()
    else:
        raise SystemExit(
            "usage: agent-status.py --install SOCKET | --watch %PANE SOCKET"
        )
