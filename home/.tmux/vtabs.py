#!/usr/bin/env python3
"""Vertical tabs for tmux: a sidebar listing sessions and windows (Herdr-lite).

Each window gets its own narrow sidebar pane on the left, so pane widths stay
stable when switching windows (a single pane that follows you around would
resize every TUI on each switch). Window labels use the pane title (e.g. a
Claude Code session name) on one line, cut with … before a "+N" pane count,
with the OSC 7501 agent state rolled up per window (see agent-status.py). A
window at a shell shows where: "$ ~/annex", or "$ attention/" deeper down. A
window running ssh is labelled "⇄ host · session" in its own colour (beside a
local agent, which keeps the window's row, that is a line of its own under it,
and the highlight is on whichever of the two has focus). With no tmux there,
what the remote shell runs, or where it is, follows the host ("⇄ host · btop",
from its "btop @ host" title); once ssh
exits, the host's last tree stays, dimmed, under "disconnected" until the pane
is used again.
A pane serving a port below 49152 or holding a stopped job gets a row under
its window ("↳ :5173 vite · stopped: vim"); P or a click opens its process
tree (process-tree.sh).

A sidebar always highlights its own window, so a hidden sidebar is already
correct the moment its window is shown: switching never waits on a redraw.
Hidden sidebars repaint every HIDDEN_EVERY seconds so that frame stays current.
Focus it (prefix+Tab, or move left into it) to navigate like choose-tree:
up/down or j/k switch windows live, 1-9 jump, Enter/Esc/Right go back,
prefix+Tab again hides the sidebars.
Mouse clicks are read by the running sidebar, not a new process.

Each window row ends in the age of its agent state ("2m +": finished two
minutes ago; "5m ~": working for five), from @agent-state-since. A finished
turn ("+") stays bright until a focused client has shown its window, then
dims, so a bright + is output you have not seen yet (vtabs.py seen, run by
hooks whether or not sidebars are shown). "…" (waiting) is a
turn that ended while its own background shells/Monitors still run: it will
resume by itself, so it does not count as wanting you. An amber "?" is a
turn that ended by asking you something ("Merge #12?", "needs your yes"; read
from the reply by agent_ask.py on the Stop hook): it stays until the next
turn, seen or not, so the sessions waiting on an answer stand apart from the
ones that are just done. prefix+g (vtabs.py
latest) jumps to the most recent thing that wants you: blocked, error, or an
unseen finish. Answers "which session just dinged?".

Dragging a sidebar's edge with the mouse resizes every sidebar and remembers
the width (@vtabs-width, saved to $XDG_STATE_HOME/tmux/vtabs-width for the next
server). Only a mouse drag counts (MouseDragEnd1Border runs vtabs.py adopt):
layout commands such as select-layout also change the sidebar's width.

Remote tmux: a window running `ssh HOST` or `mosh HOST` (attached to tmux
there) lists the remote session it shows, nested under it, with that host's
agent states. The visible sidebar polls each such host every REMOTE_EVERY
seconds in the background over its own ssh ControlMaster (~30 ms a poll; mosh
hosts too, with mosh's --ssh options). Which session a pane shows comes from
its title, or, when the remote titles "win @ host" (a tmux started over ssh),
from the remote's clients: the attached session showing that window, at the
pane's size (pick_session). Clicking a remote row selects that window on the
remote and focuses the ssh pane showing it; where that pane sits beside a local
agent, clicking the window's own row focuses the agent.

The visible sidebar publishes its remote view and wakes the hidden ones
whenever anything they show changed (Shared), so the frame a window switch
shows is already current instead of changing a moment later. Checked end to
end by tests/e2e_vtabs.py (on demand).

PRs and issues: a window running an agent shows, after its title, the PR or
issue its session last acted on ("repo#N", @agent-refs from agent_refs.py via
statusline.py). `vtabs.py SOCKET find REF` (URL, owner/repo#N or repo#N)
switches to the pane whose session touched it (exit 1: none, 3: could not
switch, e.g. no client), acted on before only viewed,
then most recent; remote panes too, in the session their ssh window shows.
vtabs-find.sh wraps it for Raycast (by default the active tab of the browser
you were last in, from ActivityWatch: vtabs-find-url.py).

Searching agent sessions: `vtabs.py SOCKET sessions` lists every agent session
you can jump to (title, harness, state, repo, refs, where), `--query TEXT`
narrows it (every word must appear; title words count most), `--json` is for
the Raycast "Search Agent Sessions" extension (macos/raycast/agent-sessions),
`--jump` goes to the clear best match (vtabs-find.sh with words instead of a
ref) and `--pick` chooses with fzf (prefix + j opens it in a popup).

Recent strip: the last few windows whose turn ended within @vtabs-recent
seconds (default 600; 0 turns it off), newest first, at the bottom of the
sidebar, "label age mark" like their rows and clickable the same way. Ended
means done/seen, asked you something, blocked or errored: what a ding was
about. Working, waiting and idle windows are not news, nor the window you are
in. With nothing that fresh, the strip takes no rows.

Recent order: `s` in the focused sidebar switches between the tree and one flat
list, most recently changed first (@vtabs-sort recent; remembered like the
width), in three parts (RecentOrder):
  active   your turn: an agent finished, asked, was blocked, failed or was
           just opened within ACTIVE_FOR
  working  does not need you: mid-turn, or only its background work still runs
  earlier  the rest
It is lazy, so rows don't jump about: a window is sorted in once, by when its
turn ended ("active") or its work began ("working"), and keeps that place for as
long as it stays in that part. A turn shorter than SETTLE leaves it
under "active", so the session you are talking to stands still. Nothing moves
while you walk the list with the keys.
A window with several agents shows the one that put it there; its "+N" takes the
colour of a question, error or unseen finish among the others.
Rows are numbered by session and window ("m24": main, window 24). A list that
is too long is cut at the end, never at the top.

Bottom widget: the output of @vtabs-widget (a command; default vtabs-widget.py
next to this file, "none" disables) fills otherwise empty rows. It gets the
sidebar's state as JSON on stdin and prints lines (SGR colours allowed), like
Claude Code's statusline. Only the visible sidebar runs it, in the background,
when the state changed or @vtabs-widget-interval seconds (default 30) passed.

One hub per tmux server (`vtabs.py SOCKET hub`) polls tmux once (1 s while a
sidebar is visible, 5 s when detached, plus immediate wake on `vtabs-wake` or
client input) and pushes changed frames over a Unix socket to a tiny C pane
client (`vtabs-pane`, with a pure-Python fallback when no C compiler is
available). If the hub exits or restarts, pane clients stay open and reconnect
automatically.

    vtabs.py SOCKET toggle            show/hide sidebars in every window
    vtabs.py SOCKET focus             show sidebars if hidden, focus this one
    vtabs.py SOCKET ensure [@WINDOW]  add sidebars where missing, if enabled
    vtabs.py SOCKET refresh           wake the hub (windows added/closed)
    vtabs.py SOCKET tidy              close windows left with only a sidebar
    vtabs.py SOCKET fit               restore sidebar width after a resize
    vtabs.py SOCKET restored          restart the sidebars after a tmux-resurrect restore
    vtabs.py SOCKET latest            go to the latest blocked/error/unseen window
    vtabs.py SOCKET expire %PANE SINCE  waiting -> done if still that turn (timer)
    vtabs.py SOCKET seen              mark finished turns on focused clients seen
    vtabs.py SOCKET adopt [@WINDOW]   take that sidebar's width for all (drag end)
    vtabs.py SOCKET find REF [--list] go to the agent pane that touched a PR/issue
    vtabs.py SOCKET sessions [--query TEXT] [--json|--jump|--pick]  agent sessions
    vtabs.py SOCKET jump TARGET %PANE go to a session (as listed by sessions --json)
    vtabs.py SOCKET render            the sidebar program (execs thin pane client)
    vtabs.py SOCKET hub               the per-server hub daemon (auto-started)

SOCKET is the tmux socket path, or - to take it from $TMUX.
"""

import contextlib
import fcntl
import fnmatch
import functools
import hashlib
import json
import mmap
import os
import re
import select
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import traceback
import unicodedata
from pathlib import Path

SOCKET = ""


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
_SERVER_ID_CACHE = ("", "")
_TMUX_PANE_CTX = None  # originating pane_id while hub handles a client's input


def _tmux_env():
    """Child env for tmux calls; preserves originating pane context in hub()."""
    if _TMUX_PANE_CTX is None:
        return None
    env = os.environ.copy()
    env["TMUX_PANE"] = _TMUX_PANE_CTX
    if SOCKET:
        env["TMUX"] = f"{SOCKET},0,0"
    return env


def _server_id():
    global _SERVER_ID_CACHE
    if _SERVER_ID_CACHE[0] != SOCKET:
        _SERVER_ID_CACHE = (SOCKET, hashlib.sha1(SOCKET.encode()).hexdigest()[:8])
    return _SERVER_ID_CACHE[1]
SHELLS = {"sh", "bash", "zsh", "fish", "dash", "ksh", "tcsh", "nu", "xonsh"}
# Priority order and glyphs match the status-bar badge in agent-status.conf.
BADGES = {
    "blocked": ("!", 221),
    "error": ("x", 196),
    "asks": ("?", 214),  # finished by asking you something (@agent-ask, agent_ask.py)
    "working": ("~", 229),
    "waiting": ("…", 110),  # turn over, own background work still running
    "done": ("+", 123),
    "seen": ("+", 242),  # done, and since shown on a focused client
    "idle": (".", 245),
}
# States that want the user, for `latest` (seen is a finish already looked at).
ATTENTION = {"blocked", "error", "asks", "done"}
PRIORITY = {state: i for i, state in enumerate(BADGES)}
LEGACY_FIELDS = (
    "session_id session_name session_attached window_id window_index window_name "
    "window_active window_bell_flag pane_id pane_pid pane_active "
    "pane_width pane_height pane_current_command pane_current_path "
    "pane_title pane_start_command @agent-state @agent-state-since "
    "@agent-seen @vtabs @cc-ctx @cc-cost @cc-cache-exp @cc-model "
    "history_size history_bytes cursor_x cursor_y @vtabs-ssh @vtabs-ssh-lost @agent-refs @agent-ask"
).split()
FIELDS = LEGACY_FIELDS + ["@agent-session", "@agent-topic", "pane_tty"]
LOCAL_FIELDS = FIELDS + ["@agent-harness", "@vtabs-ssh-verified", "@vtabs-remote", "pane_last"]
# Any sidebar in the window, or zoomed (splitting would unzoom it).
# The exact command ensure() starts a sidebar with; tmux 3.5 reports it
# double-quoted. Anything looser would match e.g. "nvim vtabs.py", and
# sidebars get killed on toggle off.
START = "exec python3 *vtabs.py * render"
SHIM_START = "exec *vtabs-pane* *vtabs.py *"
HAS_SIDEBAR = (
    "#{||:#{window_zoomed_flag},#{P:#{?#{||:#{@vtabs},#{||:"
    f'#{{m:{START},#{{pane_start_command}}}},#{{||:#{{m:"{START}",#{{pane_start_command}}}},'
    f'#{{||:#{{m:{SHIM_START},#{{pane_start_command}}}},#{{m:"{SHIM_START}",#{{pane_start_command}}}}}}}}'
    "}},1,}}}"
)
SEP = "\t"  # tmux escapes control chars in output, but not tab; titles cannot hold one
HOSTNAMES = {socket.gethostname(), socket.gethostname().split(".")[0]}


def tmux(*args, check=False):
    result = subprocess.run(
        [TMUX_BIN, "-S", SOCKET, *args],
        capture_output=True, text=True, timeout=5, env=_tmux_env(),
    )
    if check and result.returncode:
        raise SystemExit(result.stderr.strip() or f"tmux {args[0]} failed")
    return result


def option(name):
    return tmux("show-options", "-gqv", name).stdout.strip()


BATCHED_OPTIONS = (
    "@vtabs-widget",
    "@vtabs-widget-interval",
    "@vtabs-waiting-max",
    "@vtabs-recent",
    "@vtabs-session-order",
    "@vtabs-sort",
    "@cc-7d",
    "@cc-7d-reset",
    "@vtabs-enabled",
    "@vtabs-suspended",
)
OPTION_TTL = 10
_opt_cache = {}
_opt_meta = ("", 0.0)  # (socket, monotonic read_at)


def refresh_options(force=False):
    """Fetch server-wide sidebar options in one tmux call, cached for OPTION_TTL."""
    global _opt_cache, _opt_meta
    if not SOCKET:
        return
    now = time.monotonic()
    sock, read_at = _opt_meta
    if not force and sock == SOCKET and now - read_at < OPTION_TTL:
        return
    fmt = SEP.join("#{%s}" % name for name in BATCHED_OPTIONS)
    res = tmux("display-message", "-p", fmt)
    if res.returncode == 0:
        values = res.stdout.rstrip("\r\n").split(SEP)
        if len(values) == len(BATCHED_OPTIONS):
            _opt_cache = dict(zip(BATCHED_OPTIONS, (v.strip() for v in values)))
            _opt_meta = (SOCKET, now)


def cached_option(name):
    """Read an option from the batched render cache if fresh, else query tmux."""
    sock, read_at = _opt_meta
    if (
        SOCKET
        and sock == SOCKET
        and name in _opt_cache
        and time.monotonic() - read_at < OPTION_TTL * 2
    ):
        return _opt_cache[name]
    return option(name)


def enabled():
    return option("@vtabs-enabled") == "on" and not option("@vtabs-suspended")


MIN_WIDTH, DEFAULT_WIDTH = 12, 32


def width_file():
    state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return Path(state, "tmux", "vtabs-width")


def width():
    """@vtabs-width, else the width last dragged to (any server), else 32."""
    value = option("@vtabs-width")
    if not value:
        try:
            value = width_file().read_text().strip()
        except OSError:
            value = ""
    return int(value) if value.isdigit() and int(value) >= MIN_WIDTH else DEFAULT_WIDTH


def save_width(cols):
    tmux("set-option", "-g", "@vtabs-width", str(cols))
    try:
        path = width_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{cols}\n")
    except OSError:
        pass


def sort_mode():
    """"recent" or "tree" (the default), from the hub's batched option read:
    never a tmux call of its own."""
    return "recent" if _opt_cache.get("@vtabs-sort") == "recent" else "tree"


def sort_file():
    return width_file().with_name("vtabs-sort")


def set_sort(mode):
    """Switch every sidebar to `mode` now, and remember it for the next server."""
    tmux("set-option", "-g", "@vtabs-sort", mode)
    _opt_cache["@vtabs-sort"] = mode
    try:
        path = sort_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{mode}\n")
    except OSError:
        pass


def restore_sort():
    """On a new server: the order last chosen, unless tmux.conf sets one."""
    if option("@vtabs-sort"):
        return
    try:
        mode = sort_file().read_text().strip()
    except OSError:
        return
    if mode == "recent":
        tmux("set-option", "-g", "@vtabs-sort", mode)


def snapshot(overlay=True):
    """All panes, in tmux order (sessions by name, windows/panes by index),
    except that sessions named in @vtabs-session-order come first. overlay:
    apply the sidebars' latest foreground-agent scan (apply_agents)."""
    fmt = SEP.join("#{%s}" % f for f in LOCAL_FIELDS)
    out = tmux("list-panes", "-a", "-F", fmt, check=True).stdout
    panes = []
    for line in out.splitlines():
        values = line.split(SEP)
        if len(values) == len(LOCAL_FIELDS):
            pane = dict(zip(LOCAL_FIELDS, values))
            pane["sidebar"] = is_sidebar(pane)
            panes.append(pane)
    if overlay:
        apply_agents(panes, foreground_agents())
    return session_order(panes, cached_option("@vtabs-session-order") if SOCKET else "")


AGENTS_FRESH = 60  # seconds a process scan's agents are trusted (scans run every PROC_EVERY)


def foreground_agents():
    """{pane_id: harness} from the latest process scan, if recent (pane_agents)."""
    try:
        path = Procs.agents_path()
        if time.time() - path.stat().st_mtime > AGENTS_FRESH:
            return {}
        found = json.loads(path.read_text())
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


# A program installed as .../versions/2.1.354 behind a symlink (Claude Code's
# native install): macOS names the process after the file, so tmux reports the
# version. That says nothing about which program it is; its argv does.
VERSION_NAME = re.compile(r"\d+\.\d+\.\d+")
VERSIONED_PATH = re.compile(r"(?<=[^/])/versions/\d+\.\d+\.\d+$")


def apply_agents(panes, agents):
    """A pane tmux reports as its shell but whose foreground runs an agent
    (started as `tmux new-window "zsh script"`: no job control, so the agent
    stays in the shell's process group and tmux names the group leader) is
    treated as that agent: title label, harness mark, refs, find, and no
    stale-state clearing. The real command is kept as pane_shell_command.
    So is an agent tmux knows only by its version (VERSION_NAME)."""
    for p in panes:
        agent = agents.get(p["pane_id"])
        # A Python console script can appear to tmux as just "python".
        command = p["pane_current_command"]
        if agent in HARNESSES and (
            command in SHELLS
            or VERSION_NAME.fullmatch(command)
            or (agent == "gptme" and GPTME_PROCESS.fullmatch(command))
        ):
            p["pane_shell_command"] = p["pane_current_command"]
            p["pane_current_command"] = agent


def session_order(panes, order):
    """Panes with the sessions named in ORDER (space or comma separated, e.g.
    "work main fun") first, in that order; the others after them, in the order
    given (tmux's: by name). The sort is stable, so windows and panes keep
    their order inside a session."""
    rank = {}
    for name in re.split(r"[\s,]+", order.strip()):
        if name:
            rank.setdefault(name, len(rank))
    if not rank:
        return panes
    return sorted(panes, key=lambda p: rank.get(p["session_name"], len(rank)))


def is_sidebar(pane):
    # Never the title: any program can set it, and sidebars get killed.
    start = pane["pane_start_command"]
    if len(start) > 1 and start[0] == start[-1] == '"':
        start = start[1:-1]
    return (
        bool(pane["@vtabs"])
        or fnmatch.fnmatchcase(start, START)
        or fnmatch.fnmatchcase(start, SHIM_START)
    )


def windows(panes, per_session=False):
    """Group panes into {window_id: [panes]} preserving order.

    per_session keys by "$session:@window" instead, a valid tmux target: a
    window linked into several sessions is listed once in each.
    """
    grouped = {}
    for pane in panes:
        key = pane["window_id"]
        if per_session:
            key = f"{pane['session_id']}:{key}"
        grouped.setdefault(key, []).append(pane)
    return grouped


def key(pane):
    return f"{pane['session_id']}:{pane['window_id']}"


# ---------------------------------------------------------------- cell widths


@functools.lru_cache(maxsize=2048)
def char_cells(char):
    if ord(char) < 128:
        return 1
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in "WF" else 1


def cells(text):
    """Terminal columns `text` occupies (CJK and most emoji take two)."""
    if text.isascii():
        return len(text)
    return sum(char_cells(c) for c in text)


def clip(text, width, ellipsis=False):
    """Cut `text` to at most `width` columns, ending in … if cut and asked."""
    if width <= 0:
        return ""
    if text.isascii():
        if len(text) <= width:
            return text
        return (text[: width - 1] + "…") if ellipsis else text[:width]
    if cells(text) <= width:
        return text
    room = width - 1 if ellipsis else width
    out, used = [], 0
    for char in text:
        cw = char_cells(char)
        if used + cw > room:
            break
        out.append(char)
        used += cw
    if ellipsis:
        out.append("…")
    return "".join(out)


def pad(text, width):
    return text + " " * max(width - cells(text), 0)


# ---------------------------------------------------------------- labels


# A remote tmux's set-titles-string wrapped around the inner title:
# '[sess:win] TITLE (/path)' or 'sess:1:claude - "TITLE"'.
REMOTE_TITLE = (
    re.compile(r'^[^:\s"]+:\d+:\S+ - "(.*)"\s*$'),
    re.compile(r"^\[[^\]]*\]\s+(.*?)(?:\s+\((?:/|~)[^)]*\))?$"),
)


def topic_key(name, label):
    # gptme CLI reports "gptme - STATE - NAME", the TUI "gptme: NAME".
    # Keep the conversation name stable through status and tool changes.
    if name == "gptme":
        if label.startswith("gptme: "):
            return label[7:]
        label = label.removeprefix("gptme - ")
        return re.sub(r"^[^\w]*(?:generating|waiting for (?:input|confirmation)|running \S+) - ", "", label)
    return label


def session_harness(pane, remote):
    # Remote polls omit @agent-harness. A Python process reporting state
    # there is gptme.
    name = harness(pane)
    if not name and remote and pane.get("@agent-state") and GPTME_PROCESS.fullmatch(pane["pane_current_command"]):
        return "gptme"
    return name


def topic_owner_matches(pane, owner):
    # A new agent can start in the same shell with the same default title,
    # even with no OSC prompt or SessionEnd between the two runs.
    sid = pane.get("@agent-session")
    if sid:
        return owner == sid
    if type(owner) is not int or owner <= 0:
        return False
    if pane.get("remote"):
        return str(owner) in pane.get("foreground_pids", ())
    if "agent_pid" in pane:  # live_panes has a fresh scan
        return str(owner) == pane["agent_pid"]
    # The sidebar's wrapper scan can be ten seconds old. Check that the
    # actual agent still exists in this pane's terminal session.
    try:
        return str(os.getsid(owner)) == pane.get("pane_pid")
    except (OSError, OverflowError):
        return False


def topic_record(pane):
    raw = pane.get("@agent-topic")
    if raw:
        try:
            record = json.loads(raw)
        except (ValueError, RecursionError):
            return None
        if (isinstance(record, list) and len(record) in (4, 5)
                and isinstance(record[0], str) and record[0] in HARNESSES):
            return record
    return None


def at_shell(pane):
    """Whether the pane sits at a shell: no agent under it, no remote behind it."""
    return (pane["pane_current_command"] in SHELLS and not agent_under_shell(pane)
            and (bool(pane.get("remote")) or remote_tag(pane) is None))


# Another machine's home is not known here, only what homes look like.
REMOTE_HOME = re.compile(r"/(?:home|Users)/[^/]+|/root")


def shell_dir(pane):
    """Where a shell is: "~", "~/annex" and "/etc" in full, deeper just "attention/"."""
    path = pane["pane_current_path"].rstrip("/") or "/"
    if pane.get("remote"):
        m = REMOTE_HOME.match(path)
        home = m.group() if m else ""
    else:
        home = os.path.expanduser("~").rstrip("/")
    if home and path == home:
        return "~"
    parent, name = os.path.split(path)
    if home and parent == home:
        return f"~/{name}"
    return path if parent == "/" else f"{name}/"


def pane_label(pane):
    native = native_label(pane)  # what topics are keyed on, also on other hosts
    label = shell_dir(pane) if at_shell(pane) else native
    record = topic_record(pane)
    if not record:
        return label
    name = session_harness(pane, pane.get("remote"))
    # Tied to this conversation AND its original name: /rename wins. Never
    # interpret the override as a tmux format or trust remote control bytes.
    if record[0] != name or not topic_owner_matches(pane, record[1]):
        return label
    key, title = record[2:4]
    # A remote poll can see a raw launch title or hostname instead of
    # the local fallback. Only accept that exact alternate key remotely.
    if pane.get("remote") and len(record) == 5:
        key = record[4]
    if (key == topic_key(name, native) and isinstance(title, str)
            and 0 < len(title) <= 80 and title.isprintable()):
        return title
    return label


def topic(name="", title="", target=""):
    """Set a vtabs-only topic for this agent pane, or remove it with --clear."""
    target = target or os.environ.get("TMUX_PANE", "")
    if name not in HARNESSES or not re.fullmatch(r"%\d+", target):
        raise SystemExit("usage: topic HARNESS 'short title'|--clear [PANE]")
    p = next((p for p in live_panes() if p["pane_id"] == target), None)
    if not p or harness(p) != name:
        raise SystemExit("no matching agent in this pane")
    if title == "--clear":
        tmux("set-option", "-pu", "-t", target, "@agent-topic", check=True)
        return
    title = title.strip()
    if not title.isprintable() or not 1 <= len(title) <= 80:
        raise SystemExit("use 1-80 printable characters")
    key = topic_key(name, native_label(p))
    owner = p.get("@agent-session") or int(p.get("agent_pid") or 0)
    if not owner:
        raise SystemExit("cannot identify the foreground agent")
    record = [name, owner, key, title]
    remote_key = topic_key(name, native_label(dict(p, remote=True)))
    if remote_key != key:
        record.append(remote_key)
    tmux("set-option", "-p", "-t", target, "@agent-topic", json.dumps(record), check=True)


def native_label(pane):
    cmd = pane["pane_current_command"]
    where = os.path.basename(pane["pane_current_path"].rstrip("/")) or "/"
    tagged = not pane.get("remote") and remote_tag(pane) is not None  # a wrapper (session-move attach)
    if at_shell(pane):
        return where  # a shell's title is usually stale (last command)
    title = pane["pane_title"].strip()
    if cmd == "claude" and not pane.get("remote") and LAUNCH_TITLE.match(re.sub(r"^[^\w@~/(\[]+", "", title)):
        # The title fish set when it started claude; Claude Code never retitled
        # this pane (seen on sessions days old). Its transcript has the title.
        title = claude_transcript_title(pane) or title
    if cmd in ("ssh", "mosh-client", "autossh", "et") or tagged:
        title = unmosh(title)
        for pattern in REMOTE_TITLE:
            if m := pattern.match(title):
                title = m.group(1).strip()
                break  # the inner title may itself start with "[tag]"
    # Drop status glyphs Claude Code/gptme/agy prefix to the title ("✳ ", "✦ ", spinners).
    title = re.sub(r"^[^\w@~/(\[]+", "", title).strip()
    # The observer's hostname has no bearing on another machine's title.
    if title and (pane.get("remote") or title not in HOSTNAMES):
        return title
    return f"{cmd}:{where}"


# An agent under a shell that did not exec it (`fish -c claude ...`) leaves the
# pane reporting the shell, while its title starts with the agent's glyph:
# Claude Code ✳ or a braille spinner, agy ✦, Codex ◎. The glyph alone can
# outlive the agent (bash and zsh never retitle at their prompt), so it counts
# only with a live @agent-state: SessionEnd clears that on exit, and
# clear_stale() drops it from a pane left at a shell.
AGENT_TITLE = re.compile("^[\u2733\u2726\u25ce\u2800-\u28ff]")


def agent_under_shell(pane):
    return bool(pane.get("@agent-state")) and bool(AGENT_TITLE.match(pane["pane_title"]))
# A claude pane titled with its own command line: "claude", "claude --resume",
# "claude --dangerously-skip-permissions 'h" (fish's title of the launch).
LAUNCH_TITLE = re.compile(r"^claude(?:\s|$)")
_TRANSCRIPT_TITLES = {}  # transcript path -> (bytes read, last title found)


_SESSION_IDS = {}  # pane_pid -> (monotonic, session id): pane_label runs every render


def claude_session_id(pane):
    """The Claude Code session id of a local pane: the hook-set @agent-session,
    else ~/.claude/sessions/<pid>.json of the pane's process or its child."""
    if sid := pane.get("@agent-session", ""):
        return sid
    key = pane.get("pane_pid", "")
    cached = _SESSION_IDS.get(key)
    if cached and time.monotonic() - cached[0] < 60:
        return cached[1]
    if len(_SESSION_IDS) > 256:
        _SESSION_IDS.clear()
    sid = _claude_session_id_of(key)
    _SESSION_IDS[key] = (time.monotonic(), sid)
    return sid


def _claude_session_id_of(pane_pid):
    sessions = Path(os.path.expanduser("~/.claude/sessions"))
    pids = [pane_pid]
    try:
        pids += subprocess.run(
            ["pgrep", "-P", pids[0]], capture_output=True, text=True, timeout=0.5
        ).stdout.split()
    except (OSError, subprocess.TimeoutExpired):
        pass
    for pid in pids:
        try:
            return json.loads((sessions / f"{pid}.json").read_text()).get("sessionId", "")
        except (OSError, ValueError):
            continue
    return ""


def _last_record(mm, kind, start, end):
    """The last `{"type":"KIND",...}` line in mm[start:end], parsed, else None.
    rfind on the mapping: no copy of the transcript, which can be hundreds of MB."""
    needles = (b'"type":"' + kind + b'"', b'"type": "' + kind + b'"')  # compact (Claude) or spaced
    while (i := max(mm.rfind(n, start, end) for n in needles)) >= 0:
        nl = mm.rfind(b"\n", start, i)
        s = nl + 1 if nl >= 0 else start
        e = mm.find(b"\n", i, end)
        try:
            entry = json.loads(mm[s : e if e >= 0 else end])
        except ValueError:
            end = s
            continue
        if entry.get("type") == kind.decode():
            return entry
        end = s
    return None


def transcript_title(path):
    """The last custom-title (a /rename, which beats any ai-title) or else the
    last ai-title in a Claude transcript. Searches only what was appended since
    the last call, and only whole lines: a record still being written is read
    next time."""
    done, title = _TRANSCRIPT_TITLES.get(path, (0, ""))
    try:
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            if size < done:
                done, title = 0, ""
            if size > done:
                with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                    end = mm.rfind(b"\n", done, size) + 1
                    if end > done:
                        if (rename := _last_record(mm, b"custom-title", done, end)) and rename.get("customTitle"):
                            title = "=" + rename["customTitle"]
                        elif not title.startswith("="):
                            if (ai := _last_record(mm, b"ai-title", done, end)) and ai.get("aiTitle"):
                                title = ai["aiTitle"]
                        done = end
    except (OSError, ValueError):
        return ""
    _TRANSCRIPT_TITLES[path] = (done, title)
    return title.removeprefix("=")


_TRANSCRIPT_PATHS = {}  # session id -> (monotonic, transcript path or "" if not found yet)


def _transcript_path(sid):
    found_at, path = _TRANSCRIPT_PATHS.get(sid, (None, ""))
    if found_at is None or (not path and time.monotonic() - found_at > 60):
        hits = sorted(Path(os.path.expanduser("~/.claude/projects")).glob(f"*/{sid}.jsonl"))
        path = str(hits[0]) if hits else ""
        if len(_TRANSCRIPT_PATHS) > 256:
            _TRANSCRIPT_PATHS.clear()
        _TRANSCRIPT_PATHS[sid] = (time.monotonic(), path)
    return path


def claude_transcript_title(pane):
    sid = claude_session_id(pane)
    if not sid or not re.fullmatch(r"[\w-]+", sid):
        return ""
    path = _transcript_path(sid)
    return transcript_title(path) if path else ""


# "waiting" (turn over, own background work still running) becomes done after
# this long: lsof cannot tell a CI watch from a dev server that never exits,
# and a finished turn must not stay hidden from prefix+g and the bright +.
# @vtabs-waiting-max overrides it; the Stop hook's timer reads the same option.
WAITING_MAX = 600
_waiting_max = (None, 0.0)  # (value, read at): sidebars are long-lived


def waiting_max(fresh=False):
    global _waiting_max
    value, read_at = _waiting_max
    if fresh or value is None or time.monotonic() - read_at > 30:
        raw = (option("@vtabs-waiting-max") if fresh else cached_option("@vtabs-waiting-max")) if SOCKET else ""
        value = int(raw) if raw.isdigit() else WAITING_MAX
        _waiting_max = (value, time.monotonic())
    return value


def effective(pane, now=None):
    """@agent-state, with a long "waiting" counted as "done"."""
    state = pane["@agent-state"]
    since = pane.get("@agent-state-since", "")
    if state == "waiting" and since.isdigit():
        if (time.time() if now is None else now) - int(since) > waiting_max():
            return "done"
    return state


def state_of(pane):
    """@agent-state, with a done pane already looked at reported as "seen".

    A turn that ended by asking you something (agent_ask.py stamps @agent-ask
    with that turn's @agent-state-since) is "asks" until the next turn, seen
    or not: a question you looked at is still waiting on your answer.

    A Claude Code pane that reports nothing (e.g. on a host without these
    hooks) counts as working while its title shows the braille spinner."""
    state = effective(pane)
    if not state and pane.get("remote") and SPINNER.match(pane["pane_title"]):
        return "working"
    since = pane.get("@agent-state-since", "")
    if state in ("done", "waiting") and since and pane.get("@agent-ask") == since:
        return "asks"
    if state == "done" and since and pane.get("@agent-seen") == since:
        return "seen"
    return state


SPINNER = re.compile("[\u2800-\u28ff]")


def age(since, now):
    """Compact age of an epoch: now, 2m, 3h, 4d ('' if unknown)."""
    if not since.isdigit():
        return ""
    secs = max(now - int(since), 0)
    if secs < 60:
        return "now"
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= size:
            return f"{secs // size}{unit}"


def rollup(states):
    states = [s for s in states if s in PRIORITY]
    return min(states, key=PRIORITY.get) if states else ""


# The recent strip lists windows whose turn ended this recently (seconds;
# @vtabs-recent overrides it, 0 turns the strip off). Ended: what a ding is
# about, seen or not. Working/waiting/idle are not events to look at.
# Ages count whole minutes, so a multiple of 60 drops an entry on the same
# tick its age changes; shown_signature() keeps any other value exact.
RECENT_FRESH = 600
RECENT_MAX = 5
RECENT_STATES = {"blocked", "error", "asks", "done", "seen"}


def recent_fresh():
    """@vtabs-recent as the hub's batched option read last left it: never a
    tmux call of its own (render and shown_signature() run every pass)."""
    raw = _opt_cache.get("@vtabs-recent", "")
    return int(raw) if raw.isdigit() else RECENT_FRESH


def is_recent(state, since, now, fresh=None):
    """Whether a window in `state` since `since` belongs in the recent strip."""
    fresh = recent_fresh() if fresh is None else fresh
    return state in RECENT_STATES and since.isdigit() and now - int(since) < fresh


# Which agent runs in a pane, and how its window row marks it: Claude Code's
# star in its orange, Antigravity's (agy) in Gemini blue, gptme, Codex.
HARNESSES = {
    "claude": ("✳", 173),
    "agy": ("✦", 75),
    "gptme": ("◆", 114),
    "codex": ("◎", 252),
}


SHELL_MARK = ("$", 245)  # a window at a shell prompt: "$ ~/annex"


GPTME_PROCESS = re.compile(r"(?i)python[\d.]*|gptme")


def harness(pane):
    """The agent harness in a pane: @agent-harness (set by agent-status.py
    for gptme, which runs as a python process), else its command's name."""
    command = pane["pane_current_command"]
    if command == "gptme-tui":
        return "gptme"
    if command in HARNESSES:  # a running agent's own name beats a leftover tag
        return command
    if command in SHELLS:  # back at a shell: whatever ran has ended
        return None
    # The tag (gptme) only names a live agent: one that still reports a
    # state, in a process that can be it (not e.g. vim after a killed gptme).
    tag = pane.get("@agent-harness")
    if tag in HARNESSES and pane.get("@agent-state") and GPTME_PROCESS.fullmatch(command):
        return tag
    return None


# One hub pass draws every sidebar from the same snapshot, so what does not
# depend on the sidebar is worked out once per pass (render_pass()), not once
# per sidebar: 48 sidebars took ~120 ms a pass, mostly repeating this.
_PASS_MEMO = None


@contextlib.contextmanager
def render_pass():
    """Share window_info() and remote_elsewhere() across one pass's frames.
    Keys are object ids; each entry holds its input, so no id is reused while
    the memo lives. Callers get a copy of window_info() (they update() it)."""
    global _PASS_MEMO
    _PASS_MEMO = {}
    try:
        yield
    finally:
        _PASS_MEMO = None


def window_info(panes):
    """Label, rolled-up state and extra pane count for one window."""
    memo = _PASS_MEMO
    if memo is None:
        return _window_info(panes)
    key = ("w",) + tuple(map(id, panes))
    hit = memo.get(key)
    if hit is None:
        hit = memo[key] = (list(panes), _window_info(panes))
    return dict(hit[1]) if hit[1] is not None else None


def _window_info(panes):
    real = [p for p in panes if not p["sidebar"]]
    if not real:
        return None
    # Represent the window by its most urgent agent, else its active pane.
    rep = min(
        real,
        key=lambda p: (
            PRIORITY.get(state_of(p), len(PRIORITY)),
            p["pane_active"] != "1",
        ),
    )
    return {
        "pane": rep["pane_id"],
        "label": pane_label(rep),
        "state": rollup(state_of(p) for p in real),
        "since": rep.get("@agent-state-since", "") if state_of(rep) else "",
        "extra": len(real) - 1,
        "harness": harness(rep),
        "shell": at_shell(rep),
        "ref": shown_ref(rep),
    }


def row_info(wpanes):
    """window_info() as the sidebar's row shows it. In the flat list
    (RecentOrder) that is the agent which put the window there; "behind" is the
    most urgent state among the others in the +N that want you."""
    info = window_info(wpanes)
    lead = next((p for p in wpanes if p["pane_id"] == p.get("lead") and state_of(p)), None)
    if not info or not lead or not info["extra"]:
        return info
    behind = rollup(
        state_of(p) for p in wpanes if p is not lead and not p["sidebar"] and state_of(p) in ATTENTION
    )
    return {**window_info([lead]), "extra": info["extra"], "behind": behind}


# Harnesses whose statusline can write @agent-refs (statusline.py: Claude
# Code; agy once its /statusline runs statusline.py). Their SessionStart hook
# (tmux-agent-status.sh idle) drops a value a previous session left; under
# any other program the value is a leftover.
REF_WRITERS = {"claude", "agy"}


def pane_refs(pane):
    """[(owner/repo#N, acted, epoch)] from @agent-refs (agent_refs.py, via
    statusline.py), newest first; only while a harness that writes it runs
    and reports a state: the value outlives the session without SessionEnd."""
    if not pane.get("@agent-state") or harness(pane) not in REF_WRITERS:
        return []
    out = []
    for token in pane.get("@agent-refs", "").split():
        ref, _, rest = token.partition(":")
        kind, _, when = rest.partition(":")
        if "#" in ref and when.isdigit():
            out.append((ref, kind == "a", int(when)))
    return out


def shown_ref(pane):
    """The newest PR/issue the pane's session acted on, as "repo#N"."""
    acted = [ref for ref, a, _ in pane_refs(pane) if a]
    return acted[0].split("/", 1)[-1] if acted else ""


# ---------------------------------------------------------------- layout


def build(panes, me, cols, rows, focused=False, now=None, remotes=None, widget=None, procs=None,
          hidden=False):
    """Rows of the sidebar in pane `me`: [(segments, target, selected)].

    segments are (text, sgr) pairs; target is a session/window id, a remote
    window target (see remote_target) or None. The selected row is the
    sidebar's own window. All sessions are expanded; if that overflows, other
    sessions collapse. `remotes` maps a local "$s:@w" to remote_rows() input;
    `widget` is a list of segment lines shown at the bottom if they fit;
    `procs` maps pane ids to pane_procs() findings, shown under their window.
    `hidden`: this frame is shown only once its window is selected.
    """
    remotes = remotes or {}
    procs = procs or {}
    now = int(time.time()) if now is None else now
    if rows <= 0:
        return []
    if hidden:
        # This frame appears when its window is selected, which marks the
        # window's finished turn seen (vtabs.py seen): drawn so already, the +
        # does not dim right after a switch. A shown sidebar draws the real
        # state, which needs a focused client to become seen.
        panes = [
            dict(p, **{"@agent-seen": p["@agent-state-since"]})
            if p["window_id"] == me["window_id"] and effective(p) == "done" else p
            for p in panes
        ]  # fmt: skip
    # At minimum height, keep the selection instead of reserving the only
    # row for the keyboard hint.
    focused = focused and rows > 1
    sessions = {}
    listed = []  # every window in the order given, for the flat list
    recent = bool(panes) and "tier" in panes[0]  # RecentOrder marked them
    for wid, wpanes in windows(panes, per_session=True).items():
        info = row_info(wpanes)
        if info:
            first = wpanes[0]
            info.update(
                id=wid,
                index=first["window_index"],
                bell=first["window_bell_flag"] == "1",
                procs=next((
                    {**procs[p["pane_id"]], "pane": p["pane_id"]}
                    for p in wpanes if not p["sidebar"] and p["pane_id"] in procs
                ), None),
            )  # fmt: skip
            if wid in remotes and info["state"]:
                # A local agent beside the ssh pane keeps the window's row; the
                # host gets its own line below (host_row), which stands for the
                # ssh pane, so that pane is not counted in +N as well.
                remote = remotes[wid]
                info.update(mixed=True, extra=max(info["extra"] - 1, 0))
                if not remote.get("lost"):
                    info.update(inner=remote_state(remote)["state"])
            elif wid in remotes:
                # An ssh window is labelled by where it is connected; while
                # connected it shows the remote session's state, also in its
                # session's header (rolled up below).
                remote = remotes[wid]
                info.update(label=host_label(remote), shell=False)
                if remote.get("lost"):
                    info.update(remote="lost")
                else:
                    info.update(remote="live", **remote_state(remote))
            sessions.setdefault(first["session_id"], (first, []))[1].append(info)
            listed.append((first, info))

    def window_block(win, idx_w):
        """A window's row and everything nested under it."""
        sel = win["id"] == key(me)
        remote = remotes.get(win["id"])
        # Inside an ssh window, the remote window shown is the
        # selection; its local parent gets a softer highlight.
        # Beside a local agent, whichever pane has focus is the
        # selection, and the other gets the softer highlight.
        inner = sel and remote and remote_active(remote)
        here = sel and win.get("mixed") and not ssh_focused(panes, remote)
        out = list(window_rows(win, "parent" if inner and not here else sel, idx_w, cols, now))
        out.extend(proc_rows(win, idx_w))
        if remote:
            if win.get("mixed") and remote["panes"] and not remote.get("lost"):
                shade = "parent" if inner and not here else False
                out.append(host_row(remote, idx_w, cols, win["id"], shade))
            shade = ("parent" if inner else False) if here else sel
            out.extend(remote_rows(remote, shade, idx_w, cols, now, win["id"]))
        return out

    def flat():
        """One list across sessions, in the order given, under its tiers."""
        tags = session_tags(first["session_name"] for first, _ in listed)
        wins = [(first["tier"], dict(win, index=tags[first["session_name"]] + win["index"]))
                for first, win in listed]  # fmt: skip
        idx_w = max((cells(win["index"]) for _, win in wins), default=1)
        out, tier = [], None
        for at, win in wins:
            if at != tier:
                tier = at
                out.append(([(f" {at} " + "─" * max(cols - len(at) - 3, 0), "38;5;240")], None, False))
            out.extend(window_block(win, idx_w))
        return out + elsewhere_rows(False)

    def layout(collapse):
        out = []
        for sid, (first, wins) in sessions.items():
            current = sid == me["session_id"]
            folded = collapse and not current
            if out:
                out.append(([], None, False))
            head = [("▸ " if folded else "▾ ", "38;5;245")]
            head.append((first["session_name"], "1" if current else "38;5;250"))
            if folded:
                head.append((f"  {len(wins)}w", "38;5;242"))
            state = rollup(st for w in wins for st in (w["state"], w.get("inner", "")))
            out.append((badge_right(head, state, cols), sid, False))
            if not folded:
                idx_w = max(len(w["index"]) for w in wins)
                for win in wins:
                    out.extend(window_block(win, idx_w))
        return out + elsewhere_rows(collapse)

    def elsewhere_rows(collapse):
        # Remote sessions seen on a host but shown by no ssh window here: one
        # group per host, after the local sessions (not clickable).
        out = []
        for host, found in elsewhere.items():
            out.append(([], None, False))
            head = [("▸ " if collapse else "▾ ", "38;5;245"), (f"⇄ {host}", REMOTE_SGR["live"])]
            if collapse:
                head.append((f"  {len(found)}s", "38;5;242"))
            state = rollup(st for _, st in found.values())
            out.append((badge_right(head, state, cols), None, False))
            if not collapse:
                for name, (nwin, st) in found.items():
                    segs = [("  " + name, "38;5;250"), (f"  {nwin}w", "38;5;242")]
                    out.append((badge_right(segs, st, cols), None, False))
        return out

    elsewhere = remote_elsewhere(remotes)

    budget = rows - 1 if focused else rows
    # The flat list starts with what the strip would repeat.
    strip = [] if recent else recent_strip(sessions, remotes, me, cols, now, budget)
    budget -= len(strip)
    out = flat() if recent else layout(False)
    if len(out) > budget and not recent:
        out = layout(True)
    selected = next((i for i, row in enumerate(out) if row[2]), 0)
    if len(out) > budget and recent:
        # Cut at the end: the top is the point of this list. A selection
        # further down takes the last row; for a remote window, the row of its
        # ssh window ("parent") comes along.
        more = ([(" …", "38;5;242")], None, False)
        at = next((i for i, row in enumerate(out) if row[2] is True), selected)
        if budget < 3:
            out = [out[at]]
        elif at < budget - 1:
            out = out[: budget - 1] + [more]
        else:
            keep = [out[selected], out[at]] if selected != at and selected >= budget - 3 > 0 else [out[at]]
            out = out[: budget - 1 - len(keep)] + [more] + keep
    elif len(out) > budget:  # scroll so the selected window stays in view
        total = len(out)
        start = max(0, min(selected - budget // 2, total - budget))
        out = out[start : start + budget]
        more = ([(" …", "38;5;242")], None, False)
        if start > 0 and not out[0][2]:
            out[0] = more
        if start + budget < total and not out[-1][2]:
            out[-1] = more
    if widget and not focused:
        # Only into rows that would otherwise be empty: first lines first.
        room = budget - len(out) - 1  # one blank line above it
        lines = widget[: max(room, 0)]
        if lines:
            out += [([], None, False)] * (budget - len(out) - len(lines))
            out += [(line, None, False) for line in lines]
    if strip:
        out += [([], None, False)] * (budget - len(out))
        out += strip
    if focused:
        hint = f" ↑↓ switch  s {'tree' if recent else 'recent'}  g latest  1-9  ⏎ back  P procs"
        out.append(([(hint[:cols], "38;5;245")], None, False))
    return out


def recent_strip(sessions, remotes, me, cols, now, budget):
    """Rows of the recent strip: a rule, then the freshest ended windows
    (is_recent), newest first, at most RECENT_MAX and a third of the rows.
    Built from build()'s window infos and the remote polls it already has:
    no tmux calls. Skips the window shown here (local, or the remote window
    an ssh window here shows) and lists a linked window once."""
    fresh = recent_fresh()
    room = min(RECENT_MAX, budget // 3 - 1)
    if fresh <= 0 or room < 1:
        return []
    found, done = [], set()

    def add(win, uniq):
        if uniq not in done and is_recent(win["state"], win["since"], now, fresh):
            done.add(uniq)
            found.append(win)

    # Identities, never click targets: a window linked into two sessions has
    # one target per session, and one remote server can be reached under two
    # host names (aliases). Local: the window id. Remote: its window id on
    # its server, grouped as the tree groups them (remote_servers).
    server = {t: i for i, (_, targets) in enumerate(remote_servers(remotes)) for t in targets}

    def remote_id(target, wid):
        return ("remote", server.get(target, target), wid)

    # The window shown here is not news, in any session it is linked into;
    # in an ssh window, that is the remote window it shows, in every view of it.
    done.add(me["window_id"])
    for target, info in remotes.items():
        if target.rsplit(":", 1)[-1] == me["window_id"] and not info.get("lost") and info["panes"]:
            active = remote_active(info)
            if active:
                done.add(remote_id(target, active))
    for _, wins in sessions.values():
        for win in wins:
            info = remotes.get(win["id"])
            if info and not info.get("lost"):  # its remote windows, one by one
                for rpanes in windows(info["panes"] or [], per_session=True).values():
                    rinfo = window_info(rpanes)
                    first = rpanes[0]
                    if rinfo and first["session_name"] == info["session"]:
                        rinfo.update(id=remote_target(info["host"], first, win["id"]))
                        add(rinfo, remote_id(win["id"], first["window_id"]))
            if win.get("remote") != "live":  # a local window, or a local agent beside ssh
                add(win, win["id"].rsplit(":", 1)[-1])
    if not found:
        return []
    found.sort(key=lambda w: int(w["since"]), reverse=True)
    head = [(" recent " + "─" * max(cols - 9, 0), "38;5;240")]
    out = [(head, None, False)]
    for win in found[:room]:
        win = dict(win, index="", bell=False, extra=0)
        out.extend(window_rows(win, False, 0, cols, now))
    return out


ACTIVE_FOR = 900  # seconds after its turn ended that an agent still counts as active
SETTLE = 120  # seconds an active agent is busy before it moves to "working"
HOLD_ORDER = 30  # seconds after a key press in the sidebar during which no row moves
BUSY = {"working", "waiting"}  # waiting: the turn is over, its background work runs


def changed_at(pane):
    since = pane.get("@agent-state-since", "")
    return int(since) if since.isdigit() else 0


def agents_in(wpanes, remote=None):
    """The panes with an agent state in one window, those of the remote
    session an ssh pane in it shows included."""
    found = [p for p in wpanes if not p["sidebar"]]
    if remote and not remote.get("lost"):
        found += [
            p for p in remote["panes"] or []
            if p["session_name"] == remote["session"] and not p["sidebar"]
        ]  # fmt: skip
    return [p for p in found if state_of(p)]


class RecentOrder:
    """Window order of the flat list (@vtabs-sort recent), kept by the hub.

    Sorting by the last change alone would move a row on every prompt and
    every finished turn. So a window is placed once, when it enters a part of
    the list ("tier"), and keeps that place until it leaves it."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.joined = {}  # window -> (tier, when it came into it)
        self.busy = {}  # window -> since when it has been busy, turns and waits together
        self.places = {}  # window -> (position, tier, pane id of the agent that put it there)

    def apply(self, panes, remotes, now, hold=False):
        """`panes` in display order, each marked with its window's "tier" and
        "lead". `hold`: leave every window where it is; new ones go last."""
        groups = windows(panes, per_session=True)
        if not hold or not self.places:
            self.place(groups, remotes, now)
        last = len(self.places)
        found = {wid: self.places.get(wid, (last + i, "earlier", "")) for i, wid in enumerate(groups)}
        for wid, wpanes in groups.items():
            for p in wpanes:
                _, p["tier"], p["lead"] = found[wid]
        return sorted(panes, key=lambda p: found[key(p)][0])

    def tier(self, wid, agents, now):
        """(tier, the agent that decides it, since when) for one window."""
        busy = [p for p in agents if state_of(p) in BUSY]
        if busy:
            self.busy.setdefault(wid, max(map(changed_at, busy)) or now)
        else:
            self.busy.pop(wid, None)
        ended = [p for p in agents if state_of(p) not in BUSY and now - changed_at(p) < ACTIVE_FOR]
        if ended:
            lead = max(ended, key=changed_at)
            return "active", lead, changed_at(lead)
        if busy:
            began = self.busy[wid]
            short = self.joined.get(wid, ("",))[0] == "active" and now - began < SETTLE
            return "active" if short else "working", max(busy, key=changed_at), began
        lead = max(agents, key=changed_at, default=None)
        return "earlier", lead, changed_at(lead) if lead else 0

    def place(self, groups, remotes, now):
        joined, leads = {}, {}
        for wid, wpanes in groups.items():
            tier, lead, since = self.tier(wid, agents_in(wpanes, remotes.get(wid)), now)
            before = self.joined.get(wid)
            stays = before and before[0] == tier != "earlier"
            joined[wid] = before if stays else (tier, since)
            leads[wid] = lead["pane_id"] if lead and not lead.get("remote") else ""
        self.joined = joined
        self.busy = {wid: at for wid, at in self.busy.items() if wid in groups}
        # Stable: ties, and windows without an agent, keep tmux's order.
        order = sorted(joined, key=lambda w: (TIERS.index(joined[w][0]), -joined[w][1]))
        self.places = {wid: (i, joined[wid][0], leads[wid]) for i, wid in enumerate(order)}


TIERS = ("active", "working", "earlier")


def session_tags(names):
    """{session name: shortest start of it that no other session shares}, put
    before the window number in the flat list; nothing if there is only one."""
    names = set(names)
    if len(names) < 2:
        return dict.fromkeys(names, "")
    tags = {}
    for name in names:
        others = names - {name}
        tag = next((
            name[:n] for n in range(1, len(name))
            if not any(o.startswith(name[:n]) for o in others)
        ), name)  # fmt: skip
        tags[name] = tag + (":" if tag[-1:].isdigit() else "")
    return tags


def own_record(panes, pane_id):
    """This pane's record; a linked window lists it once per session, so
    prefer the session where it is being viewed."""
    return max(
        (p for p in panes if p["pane_id"] == pane_id),
        key=lambda p: (p["window_active"] == "1", p["session_attached"] != "0"),
        default=None,
    )


def window_order(panes):
    """Window ids in display order (windows that have a real pane)."""
    return [k for k, wp in windows(panes, per_session=True).items() if window_info(wp)]


def badge_right(segments, state, cols):
    """Truncate segments to fit, then right-align the state glyph."""
    room = cols - 3  # leading space, gap, glyph
    fitted, used = [], 0
    for text, sgr in segments:
        if used + cells(text) > room:
            text = clip(text, max(room - used, 0), ellipsis=True)
        fitted.append((text, sgr))
        used += cells(text)
        if used >= room:
            break
    glyph, colour = BADGES.get(state, (" ", 0))
    fitted.insert(0, (" ", ""))
    fitted.append((" " * (cols - 2 - used - 1), ""))
    fitted.append((glyph, f"1;38;5;{colour}" if colour else ""))
    return fitted


AGE_W = 3  # "now", "59m", "23h", "9d"; longer ages just push the label
MIN_LABEL = 10  # columns a title keeps before a ref is shortened or dropped


def remote_state(info):
    """Rolled-up state and newest since of the remote session shown."""
    panes = [p for p in info["panes"] or [] if p["session_name"] == info["session"]]
    real = [p for p in panes if not p["sidebar"]]
    state = rollup(state_of(p) for p in real)
    since = max((p["@agent-state-since"] for p in real if state_of(p) == state), default="")
    return {"state": state, "since": since}


def remote_target(host, pane, local=""):
    """Click target of a nested row: the remote window, and the local
    "$s:@w" it sits under (two local windows may show one host)."""
    return f"remote|{host}|{pane['session_name']}|{pane['window_id']}|{local}"


def parse_remote_target(target):
    """(host, session, window id, local) of a remote_target. Split from the
    right: a remote session name may contain "|", the ids and host cannot."""
    _, host, rest = target.split("|", 2)
    session, wid, local = rest.rsplit("|", 2)
    return host, session, wid, local


def ssh_focused(panes, info):
    """Whether the ssh pane behind `info` has its window's focus; while the
    sidebar has it, whether it goes back there."""
    pane = next((p for p in panes if p["pane_id"] == info.get("pane")), None)
    if pane is None:
        return False
    if pane["pane_active"] == "1":
        return True
    return pane.get("pane_last") == "1" and any(
        p["sidebar"] and p["pane_active"] == "1" for p in panes if p["window_id"] == pane["window_id"]
    )


def host_label(info):
    """Where an ssh pane is connected, and what it shows there: the remote tmux
    session, else what the remote shell's title says it runs."""
    shows = info["session"] or info.get("activity")
    return f"⇄ {info['host']}" + (f" · {shows}" if shows else "")


def host_row(info, idx_w, cols, target, selected=False):
    """Where a mixed window's ssh pane is connected, above its remote rows: the
    window's own row names the local agent, not the host. A click goes to the
    ssh pane."""
    segs = [(" " * idx_w + host_label(info), REMOTE_SGR["live"])]
    if info.get("pane"):
        target = f"pane|{info['pane']}|{target}"
    return badge_right(segs, "", cols), target, selected


def remote_rows(info, selected, idx_w, cols, now, local=""):
    """Rows nested under a local ssh window: the remote session it shows.
    The host's other sessions are listed once, at the bottom. `selected` is
    how the remote window shown is highlighted (see window_rows)."""
    host, session, panes = info["host"], info["session"], info["panes"]
    if info.get("lost"):  # ssh exited: the last tree seen, dimmed, unclickable
        live = remote_rows({**info, "lost": False}, False, idx_w, cols, now, local) if panes else []
        dim = [([(text, "38;5;240") for text, _ in segs], None, False) for segs, _, _ in live]
        head = [(" " * (idx_w + 2) + f"↳ {host}: disconnected", "38;5;173")]
        return [(head, None, selected)] + dim
    out = []
    if panes is None:  # no fresh poll: still connecting, or failing
        status = "no answer" if info.get("failed") else "…"
        segs = [(" " * (idx_w + 2) + f"↳ {host}: {status}", "38;5;242")]
        return [(segs, None, selected)]
    grouped = windows(panes, per_session=True)
    for wid, wpanes in grouped.items():
        win = window_info(wpanes)
        if not win:
            continue
        first = wpanes[0]
        if first["session_name"] != session:
            continue  # listed once, at the bottom (remote_elsewhere)
        win.update(id=remote_target(host, first, local), index="↳" + first["window_index"], bell=False)
        hit = selected if selected and wid.rsplit(":", 1)[-1] == remote_active(info) else False
        for segs, _, _ in window_rows(win, hit, idx_w + 2, cols, now):
            if not hit:
                segs[1] = (segs[1][0], "38;5;242")  # dim nested index
            out.append((segs, win["id"], hit))
    return out


def remote_elsewhere(remotes):
    memo = _PASS_MEMO
    if memo is None:
        return _remote_elsewhere(remotes)
    key = ("e", id(remotes))
    hit = memo.get(key)
    if hit is None:
        hit = memo[key] = (remotes, _remote_elsewhere(remotes))
    return hit[1]


def remote_servers(remotes):
    """[(host, [local targets])]: the live polls in `remotes`, one group per
    remote tmux server.

    Polls that share a pane (its pid, unique per machine, with pane id and
    session) are the same server, however ssh was invoked (ssh box, ssh
    me@box, ssh -A box, any alias); me@box and you@box running their own
    servers stay apart. A group is named by its first poll's host.
    """
    def pane_keys(panes):
        return {(p["pane_pid"], p["pane_id"], p["session_name"]) for p in panes if p.get("pane_pid")}

    servers = []  # [host, pane keys, targets]
    for target, info in remotes.items():
        if info.get("lost") or not info["panes"]:
            continue
        pids = pane_keys(info["panes"])
        group = [info["host"], pids, [target]]
        for other in [s for s in servers if s[1] & pids]:
            servers.remove(other)
            group[0] = other[0]  # named as first seen
            group[1] |= other[1]
            group[2] = other[2] + group[2]
        servers.append(group)
    return [(host, targets) for host, _, targets in servers]


def _remote_elsewhere(remotes):
    """{label: {session: (windows, state)}} for remote sessions that no local
    ssh window shows, from the hosts' live polls: one group per remote tmux
    server (remote_servers). The label is the host, or the ssh destination
    when two servers share a host name.
    """
    servers = [(host, [remotes[t] for t in targets]) for host, targets in remote_servers(remotes)]
    names = [host for host, _ in servers]
    out = {}
    for host, polls in servers:
        # A disconnected window's dim tree is stale and shows no state: its
        # session stays listed here, live.
        shown = {info["session"] for info in polls}
        found = {}  # session -> {window id: state}, from every poll of this server
        for info in polls:  # each polled on its own (cache per ssh options)
            for wpanes in windows(info["panes"], per_session=True).values():
                win = window_info(wpanes)
                name = wpanes[0]["session_name"]
                if win and name not in shown:
                    found.setdefault(name, {})[wpanes[0]["window_id"]] = win["state"]
        if found:
            label = host
            if names.count(host) > 1:  # e.g. me@box and you@box
                conn = polls[0].get("conn") or ()
                label = conn[-1] if conn else host
            base, n = label, 1
            while label in out:  # same destination, other server (e.g. another port)
                n += 1
                label = f"{base} ({n})"
            out[label] = {
                name: (len(wins), rollup(wins.values())) for name, wins in found.items()
            }
    return out


def proc_rows(win, idx_w):
    """One row under a window whose pane serves a port or has a stopped job:
    ↳ :5173 vite · :8000 python · stopped: vim. Click: its process tree."""
    found = win.get("procs")
    if not found:
        return []
    ports = {}
    for port, name in found["ports"]:
        ports.setdefault(name, []).append(str(port))
    parts = [(f":{','.join(nums)} {name}", "38;5;73") for name, nums in ports.items()]
    if found["stopped"]:
        parts.append(("stopped: " + " ".join(found["stopped"]), "38;5;179"))
    segs = [(" " * (idx_w + 2) + "↳ ", "38;5;242")]
    for i, part in enumerate(parts):
        segs += [(" · ", "38;5;242")] * bool(i) + [part]
    return [(segs, f"procs|{found['pane']}|{win['id']}", False)]


# Listening ports from here up are OS-assigned (49152+ is the IANA dynamic
# range, and macOS's), e.g. every Claude Code session's own local server:
# never shown. Servers someone starts bind lower, fixed ports.
EPHEMERAL = 49152
PROC_EVERY = 10  # seconds between process scans, while a sidebar is visible
PROC_STALE = 60


INTERPRETER = re.compile(r"(node|bun|deno|python[\d.]*|ruby|php|perl|java|npx|npm|pnpm|yarn|uvx?)")


def proc_name(args):
    """A short name for a command line; under an interpreter, its script or
    module (node …/.bin/vite → vite, python -m http.server → http.server).
    A versioned install started by its path is named by its directory
    (…/claude/versions/2.1.354 → claude: Claude Code's teammate panes)."""
    argv = args.split()
    if not argv:
        return "?"
    base = os.path.basename(VERSIONED_PATH.sub("", argv[0]))
    if not INTERPRETER.fullmatch(base.lower()):
        return base
    rest = argv[1:]
    for i, arg in enumerate(rest):
        if arg == "-m" and i + 1 < len(rest):
            return rest[i + 1]
        if not arg.startswith("-") and arg not in ("run", "exec", "x", "tool"):
            return re.sub(r"\.(m?js|cjs|ts|py|rb)$", "", os.path.basename(arg))
    return base.lower()


def pane_procs(ps_text, lsof_text, panes):
    """What is worth knowing about panes' processes, rarely there:
    {pane_id: {"ports": [(port, name)], "stopped": [name]}}.

    ps_text: `ps -ax -o pid=,ppid=,stat=,args=`; lsof_text: `lsof -nP -iTCP
    -sTCP:LISTEN -F pn`; panes: {pane_pid: pane_id}. A process belongs to the
    pane whose shell it descends from."""
    parent, stat, name = {}, {}, {}
    for line in ps_text.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4:
            pid, ppid, st, args = parts
            parent[pid], stat[pid], name[pid] = ppid, st, proc_name(args)

    def owner(pid):
        seen = set()
        while pid and pid not in seen:
            if pid in panes:
                return panes[pid]
            seen.add(pid)
            pid = parent.get(pid)
        return None

    out = {}
    listening, pid = {}, None
    for line in lsof_text.splitlines():
        if line[:1] == "p":
            pid = line[1:]
        elif line[:1] == "n" and pid:
            port = line.rsplit(":", 1)[-1]
            if port.isdigit() and int(port) < EPHEMERAL:
                listening.setdefault(pid, set()).add(int(port))  # v4 and v6: once
    for pid, ports in listening.items():
        if pane := owner(pid):
            entry = out.setdefault(pane, {"ports": [], "stopped": []})
            entry["ports"] += [(port, name.get(pid, "?")) for port in sorted(ports)]
    for pid, st in stat.items():
        # T: stopped (job control), e.g. a forgotten Ctrl-Z; t is a tracer stop.
        if st.startswith("T") and pid not in panes and (pane := owner(pid)):
            stopped = out.setdefault(pane, {"ports": [], "stopped": []})["stopped"]
            if name[pid] not in stopped:
                stopped.append(name[pid])
    for entry in out.values():
        entry["ports"].sort()
    return out


AGENTS_PS = ["ps", "-ax", "-o", "pid=,ppid=,stat=,tty=,args="]


def pane_agents(ps_text, panes, owners=None):
    """{pane_id: harness} for panes whose foreground process group (stat "+")
    on the pane's own terminal runs an agent harness under the pane's shell,
    or whose own process is one (`tmux new-window claude`).
    ps_text: AGENTS_PS output; panes: {pane_pid: pane_id}. The tty must match
    the shell's: a backgrounded `script ... claude` is foreground on its own pty.
    Optionally collect the owning pids, including directly exec'd agents."""
    parent, tty, fg_agents, own = {}, {}, [], {}
    for line in ps_text.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5:
            pid, ppid, st, term, args = parts
            parent[pid], tty[pid] = ppid, term
            name = proc_name(args)
            if name == "gptme-tui":
                name = "gptme"
            if "+" in st and name in HARNESSES:
                if pid not in panes:
                    fg_agents.append((pid, name))
                else:
                    own[panes[pid]] = name
                    if owners is not None:
                        owners[panes[pid]] = (name, pid)
    # The agent closest to the shell: one it started (agy running `claude -p`)
    # is foreground too, and may have a lower pid after wraparound.
    best = {}
    for pid, name in fg_agents:
        seen, cur, depth = set(), parent.get(pid), 1
        while cur and cur not in seen:
            if cur in panes:
                same_tty = tty.get(pid) == tty.get(cur) and tty.get(pid) not in (None, "??", "-")
                if same_tty and (panes[cur] not in best or depth < best[panes[cur]][0]):
                    best[panes[cur]] = (depth, name, pid)
                break
            seen.add(cur)
            cur = parent.get(cur)
            depth += 1
    if owners is not None:
        for pane, (_, name, pid) in best.items():
            owners.setdefault(pane, (name, pid))
    return {pane: name for pane, (_, name, _) in best.items()} | own


def procs():
    """Scan processes once and publish pane_procs() and pane_agents() for
    every sidebar (run in the background by the visible sidebar, every
    PROC_EVERY seconds)."""

    def run(*argv):
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""

    panes = dict(
        line.split(" ", 1)
        for line in tmux("list-panes", "-a", "-F", "#{pane_pid} #{pane_id}").stdout.splitlines()
        if " " in line
    )
    ps_text = run("ps", "-ax", "-o", "pid=,ppid=,stat=,args=")
    found = pane_procs(ps_text, run("lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "pn"), panes)
    agents_text = run(*AGENTS_PS)
    publish_scan(found, pane_agents(agents_text, panes) if agents_text.strip() else None)


def publish_scan(found, agents):
    """Write a process scan's findings for every sidebar: pane_procs() to
    procs-*.json and pane_agents() to its own agents-*.json (older sidebars
    read procs-*.json and draw a row per entry). agents None: ps failed, so
    keep the previous agents rather than publish "none" (which would drop
    wrapper-started agents and let clear_stale wipe their state)."""
    files = [(Procs.path(), found)] + ([(Procs.agents_path(), agents)] if agents is not None else [])
    for path, data in files:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.part")
            tmp.write_text(json.dumps(data))
            os.replace(tmp, path)
        except OSError:
            pass


class Procs:
    """Runs `vtabs.py procs` in the background and reads what it published."""

    def __init__(self):
        self.proc = None
        self.started = -1e9
        self.mtime = None
        self.own_mtime = None
        self.data = {}

    @staticmethod
    def path():
        return cache_dir() / f"procs-{_server_id()}.json"

    @staticmethod
    def agents_path():
        return cache_dir() / f"agents-{_server_id()}.json"

    def collect(self):
        """Reap a finished or hung background scan (safe while hidden)."""
        if not self.proc:
            return
        if self.proc.poll() is None:
            if time.monotonic() - self.started > 20:
                try:
                    self.proc.kill()
                    self.proc.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                self.proc = None
            return
        if self.proc.returncode == 0:
            try:
                self.own_mtime = self.path().stat().st_mtime
            except OSError:
                pass
        self.proc = None

    def cleanup(self):
        """Terminate and reap any in-flight scan on sidebar exit."""
        if not self.proc:
            return
        try:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            pass
        self.proc = None

    def maybe_run(self):
        self.collect()
        if self.proc is not None:
            return
        now = time.monotonic()
        if now - self.started < PROC_EVERY:
            return
        try:  # another visible sidebar may have just published a fresh scan
            mtime = self.path().stat().st_mtime
            age_s = time.time() - mtime
            if mtime != self.own_mtime and age_s < PROC_EVERY - 0.5:
                self.started = now - max(0.0, age_s)
                return
        except OSError:
            pass
        self.started = now
        self.proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), SOCKET, "procs"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )  # fmt: skip

    def view(self, now):
        try:
            mtime = self.path().stat().st_mtime
            if now - mtime > PROC_STALE:
                return {}
            if mtime != self.mtime:
                self.data, self.mtime = json.loads(self.path().read_text()), mtime
        except (OSError, ValueError):
            return {}
        return self.data


def process_popup(pane):
    """The process tree of `pane` in a popup (process-tree.sh, prefix+P).
    Launched asynchronously and reaped in a background thread so an open popup
    never blocks the shared hub."""
    script = Path(__file__).with_name("process-tree.sh")
    if not script.exists():
        tmux("display-message", "vtabs: process-tree.sh not installed")
        return
    try:
        proc = subprocess.Popen(
            [
                TMUX_BIN, "-S", SOCKET, "display-popup", "-E", "-w", "90%", "-h", "85%",
                "-t", pane, "-d", "#{pane_current_path}",
                f"{shlex.quote(str(script))} {shlex.quote(pane)}",
            ],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=_tmux_env(),
        )
        threading.Thread(target=proc.wait, daemon=True).start()
    except OSError:
        note_error()


REMOTE_SGR = {"live": "38;5;116", "lost": "38;5;244"}  # ssh window labels


def remote_active(info):
    """Window id of the remote session's current window: what the local ssh
    pane shows. None while disconnected or unknown."""
    if info.get("lost") or not info["panes"]:
        return None
    return next((
        p["window_id"] for p in info["panes"]
        if p["session_name"] == info["session"] and p["window_active"] == "1" and not p["sidebar"]
    ), None)  # fmt: skip


def window_rows(win, selected, idx_w, cols, now=0):
    """One row per window: titles never wrap; a cut title keeps its +N.
    `selected` is True, False or "parent" (a softer highlight, see paint: an ssh
    window whose remote window is the selection, or the remote window shown
    beside a focused local agent)."""
    idx_sgr = "38;5;203" if win["bell"] else "38;5;245"
    text_sgr = REMOTE_SGR.get(win.get("remote"), "38;5;255" if selected else "38;5;252")
    if selected:
        idx_sgr += ";1"
        text_sgr = "1;" + text_sgr
    extra = f" +{win['extra']}" if win["extra"] else ""
    when = age(win.get("since", ""), now) if win["state"] else ""
    when_w = max(AGE_W, cells(when)) + 1 if when else 0
    # "▌NN " + [harness " "] + label + extra + " " + [age + " "] + glyph + " "
    text_w = max(cols - idx_w - 5 - when_w, 4)
    mark = HARNESSES.get(win.get("harness")) or (SHELL_MARK if win.get("shell") else None)
    if mark and text_w - 2 >= 4:  # too narrow: the state glyph comes first
        text_w -= 2
    else:
        mark = None
    # The PR/issue the session last acted on, after the title; "#N" alone if
    # "repo#N" would leave the title less than MIN_LABEL columns.
    ref = win.get("ref", "")
    for shown in (f" {ref}", " #" + ref.rpartition("#")[2]) if ref else ():
        if text_w - cells(extra) - cells(shown) >= MIN_LABEL:
            ref = shown
            break
    else:
        ref = ""
    label = clip(win["label"], max(text_w - cells(extra) - cells(ref), 1), ellipsis=True)
    glyph, colour = BADGES.get(win["state"], (" ", 0))
    fresh = win["state"] in ATTENTION  # blocked/error/unseen done
    segs = [
        ("▌" if selected else " ", "38;5;67" if selected == "parent" else "38;5;39" if selected else ""),
        (" " * (idx_w - cells(win["index"])) + win["index"], idx_sgr),
        *([(" " + mark[0], f"38;5;{mark[1]}")] if mark else []),
        (" " + label, text_sgr),
        (extra, f"38;5;{BADGES[win['behind']][1] if win.get('behind') else 242}"),
        *([(ref, "38;5;109")] if ref else []),
        (" " * max(text_w - cells(label) - cells(extra) - cells(ref), 0) + " ", ""),
    ]
    if when:
        segs.append((when.rjust(when_w - 1) + " ", "38;5;250" if fresh else "38;5;242"))
    segs.append((glyph, f"1;38;5;{colour}" if colour else ""))
    return [(segs, win["id"], selected)]


def paint(rows, cols, focused):
    lines = []
    for segs, _, selected in rows:
        if selected == "parent":
            base = "48;5;236"
        else:
            base = ("48;5;31" if focused else "48;5;25") if selected else "48;5;233"
        parts = [f"\x1b[0;{base}m"]
        used = 0
        for text, sgr in segs:
            rem = cols - used
            if rem <= 0:
                text = ""
                w = 0
            else:
                w = len(text) if text.isascii() else cells(text)
                if w > rem:
                    text = clip(text, rem)
                    w = len(text) if text.isascii() else cells(text)
            used += w
            parts.append(f"\x1b[0;{base};{sgr}m{text}" if sgr else f"\x1b[0;{base}m{text}")
        if used < cols:
            parts.append(f"\x1b[0;{base}m" + " " * (cols - used))
        else:
            parts.append(f"\x1b[0;{base}m")
        lines.append("".join(parts))
    # \x1b[r first: a stale scroll region shorter than the pane made each frame
    # scroll the tree off the top, leaving only the footer visible (2026-12-19).
    # Origin unknown (a plain resize resets it in tmux 3.8), so reset defensively
    # on every frame: a pane in that state self-heals on its next frame.
    return "\x1b[r\x1b[H" + "\x1b[0m\r\n".join(lines) + "\x1b[0m\x1b[J"


# ---------------------------------------------------------------- render

KEYS = re.compile(
    rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])"  # SGR mouse
    rb"|\x1b\[[0-9;]*[A-Za-z~]|\x1bO[A-Za-z]"  # CSI/SS3 keys, focus in/out
    rb"|[\s\S]"
)
UP = {b"\x1b[A", b"\x1bOA", b"k"}
DOWN = {b"\x1b[B", b"\x1bOB", b"j"}
BACK = {b"\r", b"\n", b"\x1b", b"q", b"\t", b"l", b"\x1b[C", b"\x1bOC"}


class Sidebar:
    def __init__(self, pane):
        self.pane = pane
        self.panes = []
        self.me = None
        self.remotes = {}
        self.widget = []
        self.procs = {}
        self.pending = b""
        self.pending_rows = None
        self.last_rows = None

    def window(self, wid):
        return windows(self.panes, per_session=True).get(wid, [])

    def go(self, wid, stay, pane=None):
        """Show window `wid`; keep focus in its sidebar if `stay`, else give
        it to `pane`, or without one to the pane that had it."""
        target = self.window(wid)
        side = next((p for p in target if p["sidebar"]), None)
        real = [p for p in target if not p["sidebar"]]
        args = ["switch-client", "-t", wid]
        if stay and side:
            args += [";", "select-pane", "-t", side["pane_id"]]
        elif real and (not stay or not any(p["pane_active"] == "1" for p in real)):
            # A prior key in this read may have focused the sidebar since
            # this snapshot. Explicitly restore the recorded real pane.
            dest = next((p for p in real if p["pane_active"] == "1"), real[0])
            dest = next((p for p in real if p["pane_id"] == pane), dest)
            args += [";", "select-pane", "-t", dest["pane_id"]]
        tmux(*args)

    def visit(self, wid, shown, pane=None):
        """Follow a click to window `wid`, and to `pane` in it if given.
        `shown` is the window the client is on: a prior key in the same read
        may have switched it away from this sidebar's own."""
        if wid != key(self.me):
            self.go(wid, stay=False, pane=pane)
            return
        if wid != shown:
            tmux("switch-client", "-t", wid)
        if pane:
            tmux("select-pane", "-t", pane)

    def agent_beside_ssh(self, wid):
        """The pane a mixed window's own row names: its remote rows lead to the
        ssh pane, so this row has to lead back. None for other windows."""
        info = row_info(self.window(wid)) if wid in self.remotes else None
        return info["pane"] if info and info["state"] else None

    def back(self):
        """Return focus from the sidebar to the window's previous pane."""
        if tmux("last-pane", "-t", self.pane).returncode:
            real = [p for p in self.window(key(self.me)) if not p["sidebar"]]
            if real:
                tmux("select-pane", "-t", real[0]["pane_id"])

    def keys(self, data, flush=False):
        data = self.pending + data
        rows = self.pending_rows
        if rows is None:
            rows = self.last_rows
        if rows is None:
            rows = build(
                self.panes, self.me, *self.size(), self.focused(), None, self.remotes, self.widget,
                self.procs,
            )
        self.pending = b""
        self.pending_rows = None
        # Keep the whole batch in this process until its final sequence is
        # complete: switching panes earlier would route the remaining bytes
        # to another sidebar's stdin. Only a lone Escape has a timeout.
        partial = re.search(rb"\x1b(?:\[[0-9;<]*|O)?$", data)
        if partial and not (flush and partial.group() == b"\x1b"):
            prefix = data[:partial.start()]
            # A completed exit already discards all following input, so it
            # need not wait for a trailing sequence that will never be used.
            exits = any(
                m.group() in BACK or m.group() in (b"g", b"P") or (
                    m.group(1) == b"0" and m.group(4) == b"M"
                    and 0 <= int(m.group(3)) - 1 < len(rows)
                    and rows[int(m.group(3)) - 1][1]
                )
                for m in KEYS.finditer(prefix)
            )
            if not exits:
                self.pending, self.pending_rows = data, rows
                return
            data = prefix

        original_pane, original_me = self.pane, self.me

        def move(wid):
            self.go(wid, stay=True)
            target = self.window(wid)
            # Zoomed windows may have no sidebar. Keep advancing through
            # them, but do not treat their real pane as a focused sidebar.
            dest = next((p for p in target if p["sidebar"]), target[0] if target else None)
            if dest:
                self.pane, self.me = dest["pane_id"], dest

        try:
            for m in KEYS.finditer(data):
                k = m.group(0)
                if m.group(1) is not None:  # mouse: left press only, no wheel/drag
                    if m.group(4) != b"M" or int(m.group(1)) != 0:
                        continue
                    # Mouse coordinates belong to the pane receiving bytes,
                    # not the keyboard burst's temporary destination.
                    keyboard_pane, keyboard_me = self.pane, self.me
                    keyboard_target = key(self.me)
                    self.pane, self.me = original_pane, original_me
                    y = int(m.group(3)) - 1
                    if 0 <= y < len(rows) and rows[y][1]:
                        target = rows[y][1]
                        self.back()  # the click focused this sidebar; undo that
                        if target.startswith("procs|"):
                            _, pane, local = target.split("|", 2)
                            self.visit(local, keyboard_target)
                            process_popup(pane)
                        elif target.startswith("pane|"):
                            _, pane, local = target.split("|", 2)
                            self.visit(local, keyboard_target, pane)
                        elif target.startswith("remote|"):
                            local = parse_remote_target(target)[3]
                            info = self.remotes.get(local)
                            if info:
                                remote_select(target, info["conn"])
                            if local:  # and into the ssh pane that shows it
                                self.visit(local, keyboard_target, info and info.get("pane"))
                        elif ":" in target:  # "$session:@window", else a session
                            self.visit(target, keyboard_target, self.agent_beside_ssh(target))
                        else:
                            tmux("switch-client", "-t", target)
                        self.pending = b""
                        break
                    # An ignored click must not redirect subsequent keys.
                    self.pane, self.me = keyboard_pane, keyboard_me
                elif k in UP or k in DOWN:
                    order = window_order(self.panes)
                    if key(self.me) in order:
                        i = order.index(key(self.me))
                        move(order[(i + (1 if k in DOWN else -1)) % len(order)])
                elif k in BACK:
                    if self.me["sidebar"]:
                        self.back()
                    # Exiting discards the rest of this read, including a
                    # buffered suffix that would otherwise exit again later.
                    self.pending = b""
                    break
                elif k == b"P":  # process tree of this window's (notable) pane
                    real = [p for p in self.window(key(self.me)) if not p["sidebar"]]
                    pick = next((p for p in real if p["pane_id"] in self.procs), None)
                    pick = pick or next((p for p in real if p["pane_active"] == "1"), None)
                    pick = pick or (real[0] if real else None)
                    if self.me["sidebar"]:
                        self.back()
                    if pick:
                        process_popup(pick["pane_id"])
                    self.pending = b""
                    break
                elif k == b"g":  # jump to the newest unseen finished window
                    target = jump_latest(self.panes, key(original_me))
                    if target and target != key(original_me):
                        self.pane, self.me = original_pane, original_me
                        self.back()  # leave this window's focus on its own pane
                        self.go(target, stay=False)
                    self.pending = b""
                    break
                elif k == b"s":  # tree <-> recent, for every sidebar
                    set_sort("tree" if sort_mode() == "recent" else "recent")
                elif k.isdigit():
                    index = "10" if k == b"0" else k.decode()
                    for wid, wp in windows(self.panes, per_session=True).items():
                        first = wp[0]
                        if first["session_id"] == self.me["session_id"] and first["window_index"] == index:
                            move(wid)
                            break
        finally:
            # This process still belongs to its original pane. The temporary
            # destination context only applies to further keys in this read.
            self.pane, self.me = original_pane, original_me

    def size(self):
        return int(self.me["pane_width"]), int(self.me["pane_height"])

    def visible(self):
        return self.me["window_active"] == "1" and self.me["session_attached"] != "0"

    def focused(self):
        return self.visible() and self.me["pane_active"] == "1"

    def update(self):
        """Refresh the snapshot; False when this sidebar should exit.

        Only a gone server or pane ends it. Anything else is a moment of
        trouble (load, a stalled client, fork failing): on 2026-12-10 13
        sidebars died together of one, across sessions. Wait it out."""
        misses = 0
        while True:
            try:
                self.panes = snapshot()
            except subprocess.TimeoutExpired:
                note_error()  # each try already waited 5 s
                continue
            except SystemExit as e:
                if isinstance(e.code, int):  # killed() (SIGHUP/SIGTERM): already recorded
                    raise
                if server_gone(str(e)):
                    note_exit(self.pane, f"list-panes failed: {e}")
                    return False
                note_error()
                time.sleep(1)
                continue
            except Exception:  # e.g. OSError: fork or file limits
                note_error()
                time.sleep(1)
                continue
            self.me = own_record(self.panes, self.pane)
            if self.me is not None:
                return True
            misses += 1  # a partial listing must not close the pane: look twice
            if misses >= 2:
                note_exit(self.pane, f"own pane not in list-panes ({len(self.panes)} panes)")
                return False
            time.sleep(1)


GONE = ("no server running", "error connecting", "server exited")


def server_gone(message):
    """Whether a failed tmux call means the server itself is gone."""
    return not os.path.exists(SOCKET) or any(text in message.lower() for text in GONE)


# ---------------------------------------------------------------- remote


HIDDEN_EVERY = 30  # seconds between repaints of a hidden sidebar
HEAL_EVERY = 60  # seconds between re-adding missing sidebars (any sidebar, per server)
HEAL_RETRY = 600  # the same windows still missing after a try (e.g. too narrow)
REMOTE_EVERY = 5  # seconds between polls of one host, while a sidebar is visible
REMOTE_STALE = 60  # older results count as no answer
REDISCOVER = 60  # seconds between re-reading which host each ssh pane is on
# After ssh exits, the shell redraws for a moment (ssh's "Connection closed",
# a prompt); screen changes after that mean the pane is being used again.
LOST_SETTLE = 3
SSH_COMMANDS = {"ssh", "mosh-client", "autossh"}
# A pane that shows a remote tmux through a wrapper (session-move attach: a
# reconnect loop around `ssh -t HOST tmux -L moved attach -t =NAME`) reports the
# wrapper's shell as its command, so it says where it points instead:
# @vtabs-remote "HOST|SOCKET|SESSION|PID" (SOCKET is tmux -L's name, empty for
# the default; PID is the wrapper's, so a tag it never cleared, e.g. after a
# respawn-pane -k or a crash, stops counting once the wrapper is gone).
# The socket rides in conn as one TMUX_SOCKET_ARG element that ssh_command()
# turns into `tmux -L SOCKET` on the remote side (and conn_key() hashes).
TMUX_SOCKET_ARG = "+tmux-socket="


def remote_tag(pane):
    """{host, conn, argv_session} from a pane's live @vtabs-remote, else None."""
    parts = pane.get("@vtabs-remote", "").split("|")
    if len(parts) not in (3, 4):
        return None
    host, sock, session = parts[:3]
    if not re.fullmatch(r"[\w.:@-]+", host) or not re.fullmatch(r"[\w.-]*", sock):
        return None
    if len(parts) == 4 and not _alive(parts[3]):
        return None
    conn = ((TMUX_SOCKET_ARG + sock,) if sock else ()) + ("--", host)
    return {"host": host.rsplit("@", 1)[-1], "conn": conn, "argv_session": session or None}


def _alive(pid):
    if not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass  # exists, not ours
    return True


def is_remote_pane(pane):
    """A local pane showing another host: ssh/mosh running in it, or a live tagged wrapper."""
    return pane["pane_current_command"] in SSH_COMMANDS or remote_tag(pane) is not None
# ssh options that take a value (the destination is the first other argument).
SSH_VALUE_OPTS = set("BbcDEeFIiJLlmOoPpQRSWw")
# The remote session a local ssh pane shows, from the title a remote tmux sets
# (set-titles-string): '[sess] ...', '[sess:win] ...' or 'sess:1:win - "..."'
# (tmux's default). A tmux started over ssh titles "win @ host" (master.conf),
# which names no session: see pick_session().
REMOTE_SESSION = (
    re.compile(r"^\[([^\]:]+)(?::[^\]]*)?\](?:\s|$)"),
    re.compile(r'^([^:\s"]+):\d+:\S+ - "'),
)
# Before the first poll there is nothing to check a [name] against, so only
# whole remote-tmux titles are trusted: '[sess:win] ...', '[sess] ... (/path)'
# or 'sess:1:win - "..."'. A bare '[word] ...' is as likely vim's
# '[No Name] - VIM'.
TRUSTED_REMOTE_TITLE = (
    re.compile(r"^\[[^\]:]+:[^\]]*\](?:\s|$)"),
    re.compile(r"^\[[^\]:]+\]\s.*\((?:/|~)[^)]*\)\s*$"),
    REMOTE_SESSION[1],
)
# mosh-client puts this before the remote's title (unless MOSH_TITLE_NOPREFIX).
MOSH_PREFIX = "[mosh] "


def unmosh(title):
    """A title without mosh-client's prefix; a bare "[mosh] " (no remote title)
    is no title, never a "[mosh]" session."""
    title = title.strip()
    if title == MOSH_PREFIX.strip():
        return ""
    return title.removeprefix(MOSH_PREFIX).strip()


def note_error():
    """Keep the current exception findable (the last one wins)."""
    try:
        cache_dir().mkdir(parents=True, exist_ok=True)
        text = time.strftime("%Y-%m-%d %H:%M:%S ") + traceback.format_exc()
        (cache_dir() / "sidebar-error.log").write_text(text)
    except OSError:
        pass


EXIT_LOG_KEEP = 200  # lines of sidebar-exits.log kept


def note_exit(pane, reason):
    """Record why a sidebar went away; heal() puts it back within a minute, so
    without this a lost sidebar leaves no trace. Appends (unlike note_error):
    the pattern across exits is the evidence. Never raises: it runs on the
    way out, from signal handlers too."""
    try:
        cache_dir().mkdir(parents=True, exist_ok=True)
        log = cache_dir() / "sidebar-exits.log"
        reason = " | ".join(str(reason).strip().splitlines()[-3:])
        # One append per exit (O_APPEND: sidebars dying together, e.g. on
        # toggle, never clobber each other); trimmed now and then by an atomic
        # replace. A lock spans append and trim, so a trim cannot drop another
        # sidebar's line; non-blocking with a short retry, since a signal can
        # arrive while this very process holds it (then: best effort).
        with open(log.with_name("sidebar-exits.lock"), "a") as lock:
            for _ in range(20):
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    time.sleep(0.01)
            with open(log, "a") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {pane} pid={os.getpid()} {reason}\n")
            if log.stat().st_size > EXIT_LOG_KEEP * 400:
                lines = log.read_text().splitlines()[-EXIT_LOG_KEEP:]
                tmp = log.with_name(f"{log.name}.{os.getpid()}.part")
                tmp.write_text("\n".join(lines) + "\n")
                os.replace(tmp, log)
    except Exception:
        pass


def missing_sidebars(panes):
    """Windows without a sidebar."""
    return [wid for wid, wpanes in windows(panes).items() if not any(p["sidebar"] for p in wpanes)]


def heal(panes, now):
    """Put back sidebars that died (a crash, a kill).

    Every sidebar checks, hidden ones too: the visible window's own sidebar
    is the likeliest to be gone (it polls most). At most one ensure() per
    HEAL_EVERY per server, and none when only zoomed windows lack one
    (ensure() skips them: splitting would unzoom). The same windows still
    missing after a try, never seen healed (e.g. too narrow to split), wait
    HEAL_RETRY instead.
    """
    missing = set(missing_sidebars(panes))
    stamp = cache_dir() / f"heal-{_server_id()}"
    if not missing:
        try:  # healed: a later loss of the same windows is a new one
            st = stamp.stat()
            if st.st_size:
                stamp.write_text("")
                os.utime(stamp, (st.st_mtime, st.st_mtime))  # keep the last try's time
        except OSError:
            pass
        return
    key = " ".join(sorted(missing))
    try:
        tried = stamp.read_text()
        wait = HEAL_RETRY if tried == key else HEAL_EVERY
        if now - stamp.stat().st_mtime < wait:
            return
    except OSError:
        pass
    cache_dir().mkdir(parents=True, exist_ok=True)
    # The time rate-limits every sidebar's check; which windows were tried is
    # recorded only once the try really started (a timeout here is no try).
    stamp.write_text("")
    os.utime(stamp, (now, now))
    zoomed = tmux("list-windows", "-a", "-F", "#{window_id} #{window_zoomed_flag}").stdout
    if not missing <= {line.split()[0] for line in zoomed.splitlines() if line.endswith(" 1")}:
        # In the background: ensure() makes several tmux calls, and this
        # process must keep answering keys meanwhile.
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), SOCKET, "ensure"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    stamp.write_text(key)
    os.utime(stamp, (now, now))


def cache_dir():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base, "tmux-vtabs")


# ssh flags/options that would break or bother a background poll: no command
# (-N), backgrounding (-f), tty requests (-t mangles output), port/stdio
# forwards (-L -R -D -W -w would re-bind on every poll), control socket and
# log options (ours win). Everything else (-p -l -i -J -F -o ...) is kept, so
# a poll connects as the pane's own ssh does.
SSH_DROP_FLAGS = set("NfnTtGVsq")
SSH_DROP_VALUE_OPTS = set("LRDWwOSEQe")


def _consume_ssh_opts(args, i, stop_on_long=False, mosh_port=None):
    """Parse ssh flags/value options starting at args[i], returning (keep, next_i)."""
    keep = []
    while i < len(args):
        arg = args[i]
        if arg == "--" or (stop_on_long and arg.startswith("--")):
            break
        if not (arg.startswith("-") and len(arg) > 1):
            break
        if stop_on_long and arg in ("-a", "-n", "-o"):
            # Inside mosh's space-joined cmdline, -a/-n are mosh flags and bare
            # -o is --predict-overwrite unless followed by an ssh Key=Value.
            if arg != "-o" or i + 1 >= len(args) or "=" not in args[i + 1]:
                break
        if stop_on_long and arg == "-p" and mosh_port is not None:
            nxt = args[i + 1] if i + 1 < len(args) else ""
            if is_mosh_port(nxt, mosh_port):
                break
        i += 1
        for j, ch in enumerate(arg[1:], 1):
            if ch in SSH_VALUE_OPTS:
                value = arg[j + 1 :]
                if not value:
                    value = args[i] if i < len(args) else ""
                    i += 1
                if ch not in SSH_DROP_VALUE_OPTS:
                    keep += [f"-{ch}", value]
                break
            if ch not in SSH_DROP_FLAGS:
                keep.append(f"-{ch}")
    return keep, i


def _clean_tmux_session(target):
    """Normalize a tmux -t/-s target to a bare session name, or None."""
    if not target:
        return None
    target = target.strip().strip("'\"")
    if not target or target[0] in "$@%":
        return None
    if target.startswith("="):
        target = target[1:]
    session = target.split(":", 1)[0].strip()
    if not session or any(ch in session for ch in ("\t", "\n", "\r")):
        return None
    return session


TMUX_GLOBAL_VALUE_OPTS = set("cFfLS")
TMUX_ATTACH_CMDS = {"a", "at", "att", "atta", "attac", "attach", "attach-session"}
TMUX_NEW_CMDS = {"new", "new-session"}


def remote_tmux_session_from_argv(remote_argv):
    """Extract a target tmux session name from a remote command argv, or None."""
    tokens = list(remote_argv)
    if not tokens:
        return None
    if len(tokens) == 1 and any(ch.isspace() for ch in tokens[0]):
        try:
            tokens = shlex.split(tokens[0])
        except ValueError:
            tokens = tokens[0].split()
    for i, tok in enumerate(tokens):
        if os.path.basename(tok) in SHELLS and i + 2 < len(tokens) and tokens[i + 1].startswith("-") and "c" in tokens[i + 1]:
            inner = " ".join(tokens[i + 2 :])
            try:
                tokens = shlex.split(inner)
            except ValueError:
                tokens = inner.split()
            break
    start = next((i for i, tok in enumerate(tokens) if os.path.basename(tok) == "tmux"), None)
    if start is None:
        return None
    i = start + 1
    while i < len(tokens) and tokens[i].startswith("-") and len(tokens[i]) > 1:
        opt = tokens[i]
        i += 1
        for j, ch in enumerate(opt[1:], 1):
            if ch in TMUX_GLOBAL_VALUE_OPTS:
                if not opt[j + 1 :] and i < len(tokens):
                    i += 1
                break
    if i >= len(tokens):
        return None
    sub, i = tokens[i], i + 1
    if sub in TMUX_ATTACH_CMDS or sub == "switch-client":
        want, val_opts = "t", set("cftr")
    elif sub in TMUX_NEW_CMDS:
        want, val_opts = "s", set("cefnstxy")
    else:
        return None
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            break
        if tok.startswith("-") and len(tok) > 1:
            i += 1
            for j, ch in enumerate(tok[1:], 1):
                if ch in val_opts:
                    val = tok[j + 1 :]
                    if not val and i < len(tokens):
                        val = tokens[i]
                        i += 1
                    if ch == want:
                        return _clean_tmux_session(val)
                    break
            continue
        break
    return None


def ssh_command_info(argv):
    """(host, conn, argv_session) of an ssh command line, or None."""
    args = argv[1:]
    keep, i = _consume_ssh_opts(args, 0)
    if i < len(args) and args[i] == "--":
        i += 1
    if i >= len(args):
        return None
    dest = args[i]
    host = dest.rsplit("@", 1)[-1]
    if not re.fullmatch(r"[\w.:-]+", host):
        return None
    return host, tuple(keep + ["--", dest]), remote_tmux_session_from_argv(args[i + 1 :])


def ssh_target(argv):
    """(host, connection args) of an ssh command line, or None.

    host is the bare name for display; the args are the pane's own options
    (minus SSH_DROP_*) and its destination as typed, user@ included."""
    info = ssh_command_info(argv)
    return (info[0], info[1]) if info else None


def ssh_command(conn, remote_cmd):
    """argv running remote_cmd over the pane's connection, through our own
    ControlMaster. Our -o options come first: ssh keeps the first value."""
    sockets = [c[len(TMUX_SOCKET_ARG):] for c in conn if c.startswith(TMUX_SOCKET_ARG)]
    if sockets:
        conn = [c for c in conn if not c.startswith(TMUX_SOCKET_ARG)]
        # Every tmux the remote command runs (poll: `tmux ... && tmux ...`) talks to that server.
        remote_cmd = re.sub(r"(^|&& |; |\|\| )tmux ", rf"\1tmux -L {shlex.quote(sockets[0])} ", remote_cmd)
    directory = cache_dir()
    return [
        "ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
        # A Host entry that auto-attaches (RemoteCommand tmux new -A ...)
        # would refuse a command-line command.
        "-o", "RemoteCommand=none", "-o", "RequestTTY=no",
        "-o", "ControlMaster=auto", "-o", "ControlPersist=120",
        "-o", f"ControlPath={directory}/ssh-%C",
        *conn, remote_cmd,
    ]  # fmt: skip


def conn_key(host, conn):
    """Cache key: the host plus a hash of how it is reached (user, port...)."""
    digest = hashlib.sha1("\0".join(conn).encode()).hexdigest()[:8]
    return f"{host}-{digest}"


def parse_remote_children(ps_text, panes):
    """Pure process-tree resolver: {pane_pid: {host, conn, argv_session}}.

    ps_text is `ps -ax -o pid=,ppid=,command=`. Walks ancestors so direct ssh /
    mosh-client panes, shell children, and grandchildren (e.g. autossh -> ssh)
    all resolve from one `ps` call without per-pane subprocesses.
    """
    pids = {p["pane_pid"] for p in panes if p["pane_current_command"] in SSH_COMMANDS}
    if not pids:
        return {}
    parent, cmds = {}, {}
    for line in ps_text.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3:
            pid, ppid, command = parts
            parent[pid], cmds[pid] = ppid, command

    def owner(pid):
        seen, cur, depth = set(), pid, 0
        while cur and cur not in seen:
            if cur in pids:
                return cur, depth
            seen.add(cur)
            cur = parent.get(cur)
            depth += 1
        return None, None

    found, depths = {}, {}
    for pid, command in cmds.items():
        if info := conn_info(command.split()):
            pane_pid, depth = owner(pid)
            # Shallowest descendant wins: e.g. `ssh -J bastion host` (depth 1)
            # beats its ProxyCommand child `ssh -W [host]:22 bastion` (depth 2)
            # regardless of PID order.
            if pane_pid and (pane_pid not in depths or depth < depths[pane_pid]):
                host, conn, argv_session = info
                found[pane_pid] = {"host": host, "conn": conn, "argv_session": argv_session}
                depths[pane_pid] = depth
    return found


def remote_children(panes):
    """{pane_pid: {host, conn, argv_session}} for ssh/mosh/autossh panes, and
    for panes tagged @vtabs-remote (the tag wins: it names the socket too)."""
    found = {}
    if any(p["pane_current_command"] in SSH_COMMANDS for p in panes):
        out = subprocess.run(
            ["ps", "-ax", "-o", "pid=,ppid=,command="], capture_output=True, text=True
        ).stdout
        found = parse_remote_children(out, panes)
    for p in panes:
        if info := remote_tag(p):
            found[p["pane_pid"]] = info
    return found


def ssh_children(panes):
    """{pane_pid: (host, conn)} for local panes running ssh/mosh/autossh: read
    from the child process tree, not the title."""
    return {pid: (info["host"], info["conn"]) for pid, info in remote_children(panes).items()}


_DEFAULT_SSH_CHILDREN = ssh_children


def conn_info(argv):
    """(host, conn, argv_session) of an ssh or mosh-client command line, else None."""
    name = os.path.basename(argv[0]) if argv else ""
    if name == "ssh":
        return ssh_command_info(argv)
    if name == "mosh-client":
        return mosh_command_info(argv)
    return None


def conn_target(argv):
    """ssh_target() of an ssh or mosh-client command line, else None."""
    info = conn_info(argv)
    return (info[0], info[1]) if info else None


# mosh's own options that take a value (--opt=value is one argument anyway).
MOSH_VALUE_OPTS = {
    "-p", "--port", "--client", "--server", "--ssh", "--predict", "--family",
    "--bind-server", "--experimental-remote-ip",
}  # fmt: skip


def is_mosh_port(value, port):
    """Whether a -p value is mosh's own: the UDP port mosh-client was given
    (its last argument), or a PORT:PORT range holding it."""
    low, _, high = value.partition(":")
    if not (low.isdigit() and port.isdigit() and (high or low).isdigit()):
        return False
    return int(low) <= int(port) <= int(high or low)


def mosh_command_info(argv):
    """(host, ssh conn args, argv_session) for a mosh-client, from how mosh was invoked.

    The mosh wrapper execs `mosh-client "-# ARGS |" IP PORT`, ARGS being its
    own command line joined by spaces (ps shows them split again). The
    remote tmux is polled over ssh, as mosh itself reached the host: with
    its --ssh command's options."""
    if "-#" not in argv or len(argv) < 4 or argv[-3] != "|":
        return None
    port = argv[-1]
    args = argv[argv.index("-#") + 1 : -3]
    # mosh joined its argv with spaces: a quoted --ssh value (e.g. a
    # ProxyCommand) cannot be split back reliably. No tree beats polling
    # the wrong host (the jump host instead of the destination).
    if any(a.startswith("--ssh") for a in args) and any(q in a for a in args for q in "\"'"):
        return None
    ssh_keep, dest, remote_argv, i = [], None, [], 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            if i < len(args):
                dest = args[i]
                remote_argv = args[i + 1 :]
            break
        if arg == "--local":
            return None  # local mosh-server, not a remote host
        if not arg.startswith("-") or arg == "-":
            dest = arg
            remote_argv = args[i:]
            if remote_argv and remote_argv[0] == "--":
                remote_argv = remote_argv[1:]
            break
        name, eq, value = arg.partition("=")
        if name in MOSH_VALUE_OPTS and not eq:
            value = args[i] if i < len(args) else ""
            i += 1
        if name == "--ssh":
            # --ssh="ssh -p 2222" arrives split: parse any inline ssh options
            # from value and following tokens up to mosh's own next option.
            inline = value.split()[1:]
            extra_inline, _ = _consume_ssh_opts(inline, 0)
            extra, i = _consume_ssh_opts(args, i, stop_on_long=True, mosh_port=port)
            ssh_keep = extra_inline + extra
    if not dest:
        return None
    host = dest.rsplit("@", 1)[-1]
    if not re.fullmatch(r"[\w.:-]+", host):
        return None
    return host, tuple(ssh_keep + ["--", dest]), remote_tmux_session_from_argv(remote_argv)


def mosh_target(argv):
    """ssh_target() for a mosh-client, from how mosh was invoked."""
    info = mosh_command_info(argv)
    return (info[0], info[1]) if info else None


def remote_session(title):
    title = unmosh(title)
    for pattern in REMOTE_SESSION:
        if m := pattern.match(title):
            return m.group(1)
    return None


def title_window(title):
    """The window name in a nested tmux's "win @ host" title, else None."""
    title = unmosh(title)
    name, at, _ = title.rpartition(" @ ")
    return name if at and name else None


def match_status_line(lines, candidates, window=None):
    """Find which candidate tmux session name sits at the left edge of the remote
    status bar (bottom or top non-empty line of a captured pane). Anchored to
    status-left so mid-line window indices like `1:zsh` never match; longest
    match wins, tie-broken deterministically by name.

    `window` (the shown window's name, from the title): a status bar lists
    window names, so a line without it is screen content, not a status bar
    ("1 file changed" with the status bar off is not session 1)."""
    nonempty = [line for line in lines if line.strip()]
    if not nonempty or not candidates:
        return None
    edge_lines = [nonempty[-1]] + ([nonempty[0]] if len(nonempty) > 1 else [])
    ordered = sorted(candidates, key=lambda name: (-len(name), name))
    for line in edge_lines:
        if window and window not in line:
            continue
        for name in ordered:
            pat = rf"^[\s\[\(\u2500-\u257f\ue0b0-\ue0b3]*{re.escape(name)}(?:$|[\s\]\)\u2500-\u257f\ue0b0-\ue0b3])"
            if re.search(pat, line):
                return name
    return None


def pick_session(
    title, panes, clients, size, previous=None,
    argv_session=None, claimed=None, status_probe=None, pane_id=None, strict=False,
    previous_verified=False, claimed_here=None,
):
    """The remote session a local ssh/mosh pane shows.

    The title names it when the remote tmux puts the session in it. A tmux
    started over ssh only titles "win @ host": then it is a session with a
    client attached whose current window has that name, at the local pane's
    size (the remote client is that pane), disambiguated when needed via the
    pane's remote status line, ssh/mosh argv, unclaimed sibling sessions, the
    one seen before if it still fits, else the most recently active one.

    `claimed` counts the sibling panes showing each session, `claimed_here`
    those of them at this pane's size (default: all of them)."""
    named = remote_session(title)
    if not panes:  # no poll yet (or failing): nothing to check a name against
        # In a "win @ host" title, "[wip] notes" is likely a window's name.
        whole = any(t.match(unmosh(title)) for t in TRUSTED_REMOTE_TITLE)
        if not previous_verified and not whole and title_window(title) is None and previous == named:
            previous = None  # may have come from this untrusted title (older tag)
        trusted = named if whole and title_window(title) is None else None
        return trusted or (previous if previous_verified else None) or argv_session or previous or None
    # "[wip] notes @ host" is a window named "[wip] notes", not session wip:
    # when a window by that full name is shown, the window match decides.
    full = title_window(title)
    shown_as_window = full is not None and any(
        p["window_active"] == "1" and p.get("window_name") == full for p in panes
    )
    if named and not shown_as_window and any(p["session_name"] == named for p in panes):
        return named
    # Per session, all its clients' sizes, count, and latest activity among them
    # (a session can have several clients, e.g. a phone and this pane).
    sizes, active, client_counts, here_counts = {}, {}, {}, {}
    for c in clients:
        if c["size"] == size:
            here_counts[c["session"]] = here_counts.get(c["session"], 0) + 1
        sizes.setdefault(c["session"], set()).add(c["size"])
        active[c["session"]] = max(active.get(c["session"], 0), c["activity"])
        client_counts[c["session"]] = client_counts.get(c["session"], 0) + 1
    if not sizes:  # no client list: sessions tmux says are attached
        for p in panes:
            if p["session_attached"] != "0":
                sizes.setdefault(p["session_name"], set())
                active.setdefault(p["session_name"], 0)
    all_attached = len(sizes)
    candidates = sorted(sizes, key=lambda s: active[s])  # most recent last
    claimed_counts = (
        dict(claimed) if isinstance(claimed, dict)
        else {s: 1 for s in (claimed or ())}
    )
    if claimed_here is None:
        claimed_here = claimed_counts

    matched = False  # did any hint point at a session (else: no guessing)
    win_matched = False

    def narrow(keep, evidence=True):
        nonlocal candidates, matched
        kept = [s for s in candidates if keep(s)]
        if kept:  # a hint that rules out everything is a wrong hint
            candidates = kept
            if evidence:
                matched = True

    win = title_window(title)
    if win is not None:
        shown = {
            p["session_name"] for p in panes
            if p["window_active"] == "1" and p.get("window_name") == win
        }  # fmt: skip
        narrow(lambda s: s in shown)
        win_matched = matched
    if strict:
        # Pass 1: only claim sessions unambiguously identified by title/window.
        return candidates[0] if win_matched and len(candidates) == 1 else None
    # When no window title matched (e.g. a plain `user@box: ~` shell at the same
    # WxH as a sibling tmux pane), a remote session whose attached clients are
    # already accounted for by sibling panes has no unclaimed client left here.
    # Nor has one whose clients at this size are: the spare one is elsewhere
    # (a phone on the same session), and the size is the sibling's.
    if not win_matched and client_counts and claimed_counts:
        candidates = [
            s for s in candidates
            if client_counts.get(s, 0) > claimed_counts.get(s, 0)
            and not 0 < here_counts.get(s, 0) <= claimed_here.get(s, 0)
        ]  # fmt: skip
        if not candidates:
            if argv_session and any(p["session_name"] == argv_session for p in panes):
                return argv_session
            return None
    # Client size narrows candidates, and only establishes evidence when the
    # title already looks like a nested tmux (`win @ host`): a plain shell
    # (`user@box: ~`) shares the same WxH as every sibling window under vtabs.
    narrow(lambda s: size in sizes[s], evidence=win is not None)
    if len(candidates) > 1:
        if status_probe and pane_id and (probed := status_probe(pane_id, title, set(candidates))):
            return probed
        if matched and previous in candidates:  # keep an already-resolved session (multiple panes may share it)
            return previous
        if argv_session in candidates:
            return argv_session
        if matched and claimed_counts:
            unclaimed = [s for s in candidates if s not in claimed_counts]
            if len(unclaimed) == 1:
                return unclaimed[0]
    if matched and previous in candidates:  # e.g. two clients at this size
        return previous
    if matched or (all_attached == 1 and len(candidates) == 1):
        return candidates[-1] if candidates else None  # clients sort by activity
    if argv_session and any(p["session_name"] == argv_session for p in panes):
        return argv_session
    # Nothing points at a session (e.g. a plain shell on a host where others
    # have tmux attached): this pane shows none of them.
    return None


CLIENT_FIELDS = ("client_session", "client_width", "client_height", "client_activity")
# One poll: the panes, then a row per attached client ("client" + fields).
POLL_COMMAND = "tmux list-panes -a -F {panes} && tmux list-clients -F {clients}"


def poll_command():
    panes = SEP.join("#{%s}" % f for f in FIELDS)
    clients = SEP.join(["client", *("#{%s}" % f for f in CLIENT_FIELDS)])
    command = POLL_COMMAND.format(panes=shlex.quote(panes), clients=shlex.quote(clients))
    # A remote wrapper can look like bash/python, with no OSC status.
    # Send only foreground harness/runner, terminal and pid, never argv. One
    # optional ps per poll. A missing ps/awk must not lose the tmux rows.
    scan = r"""ps -x -o tty=,stat=,pid=,comm= 2>/dev/null | awk '
        $2 ~ /[+]/ {
            sub(/\/versions\/[0-9]+[.][0-9]+[.][0-9]+$/, "", $4)
            sub(/^.*\//, "", $4)
            if (tolower($4) ~ /^(python[0-9.]*|node|bun)$/) $4 = "runner"
            if ($4 ~ /^(claude|codex|agy|gptme|gptme-tui|runner)$/)
                print "agent\t" $1 "\t" $4 "\t" $3
        }' 2>/dev/null; :"""
    return command + " && sh -c " + shlex.quote(scan)


# Columns of caches written before window_name (e.g. kept disconnected trees).
# Cache files written by older versions: before @agent-ask, before @agent-refs,
# and before window_name.
OLD_LAYOUTS = (
    [f for f in LEGACY_FIELDS if f != "@agent-ask"],
    [f for f in LEGACY_FIELDS if f not in ("@agent-ask", "@agent-refs")],
    [f for f in LEGACY_FIELDS if f not in ("@agent-ask", "@agent-refs", "window_name")],
)
LAYOUTS = {len(fields): fields for fields in (FIELDS, LEGACY_FIELDS, *OLD_LAYOUTS)}


def parse_remote(text, host):
    """(panes marked remote, clients) of a poll's output."""
    panes, clients = [], []
    agents = {}
    for line in text.splitlines():
        values = line.split(SEP)
        if len(values) in LAYOUTS:
            pane = dict(zip(LAYOUTS[len(values)], values))
            pane.setdefault("window_name", "")
            pane.setdefault("@agent-refs", "")
            pane.setdefault("@agent-ask", "")
            pane["sidebar"] = is_sidebar(pane)
            pane["remote"] = host
            panes.append(pane)
        elif values[0] == "client" and len(values) == len(CLIENT_FIELDS) + 1:
            session, cols, rows, activity = values[1:]
            act = int(activity) if activity.isdigit() else 0
            clients.append({"session": session, "size": f"{cols}x{rows}", "activity": act})
        elif len(values) == 4 and values[0] == "agent":
            _, tty, agent, pid = values
            if agent == "gptme-tui":
                agent = "gptme"
            if (agent in HARNESSES or agent == "runner") and pid.isdecimal():
                agents.setdefault(tty, {})[pid] = agent
    for p in panes:
        if not p.get("@agent-topic") and not VERSION_NAME.fullmatch(p["pane_current_command"]):
            continue
        tty = p.get("pane_tty", "").removeprefix("/dev/")
        # BSD ps abbreviates /dev/ttys001 to s001. Ambiguous groups stay
        # untouched (e.g. a second harness launched by the first).
        found = agents.get(tty) or agents.get(tty.removeprefix("tty"), {})
        p["foreground_pids"] = list(found)
        names = set(found.values()) - {"runner"}
        if found and not names:
            # macOS can report only the Python interpreter for gptme-tui.
            # Trust a recorded harness only for its own foreground PID.
            record = topic_record(p)
            if record and type(record[1]) is int and topic_owner_matches(p, record[1]):
                names.add(record[0])
        if tty and len(names) == 1:
            apply_agents([p], {p["pane_id"]: next(iter(names))})
    return panes, clients


_REMOTE_PARSE_CACHE = {}  # (path_str, host) -> (ino, mtime_ns, size, (panes, clients))


def load_remote(host, now, ckey=None, stale_ok=False, clients=False):
    """The host's cached panes (marked remote), or None if missing or stale;
    with clients, (panes, clients)."""
    path = cache_dir() / f"remote-{ckey or host}.tsv"
    try:
        st = path.stat()
        if not stale_ok and now - st.st_mtime > REMOTE_STALE:
            return (None, []) if clients else None
        ck = (str(path), host)
        cached = _REMOTE_PARSE_CACHE.get(ck)
        if cached and cached[:3] == (st.st_ino, st.st_mtime_ns, st.st_size):
            found = cached[3]
        else:
            found = parse_remote(path.read_text(), host)
            if len(_REMOTE_PARSE_CACHE) > 64:
                _REMOTE_PARSE_CACHE.clear()
            _REMOTE_PARSE_CACHE[ck] = (st.st_ino, st.st_mtime_ns, st.st_size, found)
    except OSError:
        return (None, []) if clients else None
    return found if clients else found[0]


def _discover_title_key(title):
    """Normalize a remote pane title for discovery: ignore braille spinner ticks
    (bare or inside wrapped remote titles) so a spinning remote agent never
    triggers `ps -ax` every second."""
    return re.sub(r"[\u2800-\u28ff]", "", unmosh(title)).strip()


class Remotes:
    """Background polls of the hosts that local ssh/mosh panes are attached to."""

    def __init__(self):
        self.hosts = {}  # pane_pid -> (host, conn), refreshed when ssh panes change
        self.argv_sessions = {}  # pane_pid -> session from ssh/mosh command line
        self.sig = None
        self.found_at = 0.0
        self.running = {}  # ckey -> (Popen, tmp path)
        self.failed = set()  # ckeys whose last poll failed
        self.last = {}  # ckey -> monotonic time of the last poll start
        self.own_mtime = {}  # ckey -> mtime of the last file this sidebar published
        self.status_cache = {}  # (pane_id, title, frozenset(cands)) -> (monotonic, session)
        sweep_parts()

    def discover(self, panes):
        """Re-resolve hosts when ssh/mosh panes or their non-spinner titles change
        (a pane can exit `ssh a` and run `ssh b` under the same shell pid), and
        at least every REDISCOVER seconds for changes no render saw."""
        sig = frozenset(
            (p["pane_pid"], p["pane_current_command"], _discover_title_key(p["pane_title"]))
            for p in panes
            if is_remote_pane(p)
        ) | frozenset((p["pane_pid"], p.get("@vtabs-remote")) for p in panes if p.get("@vtabs-remote"))
        now = time.monotonic()
        if sig != self.sig or now - self.found_at > REDISCOVER:
            self.sig, self.found_at = sig, now
            if ssh_children is _DEFAULT_SSH_CHILDREN:
                found = remote_children(panes)
                self.hosts = {pid: (info["host"], info["conn"]) for pid, info in found.items()}
                self.argv_sessions = {
                    pid: info["argv_session"] for pid, info in found.items() if info["argv_session"]
                }
            else:  # unit test patched vtabs.ssh_children
                self.hosts = ssh_children(panes)
                self.argv_sessions = {}

    def collect(self):
        """Reap finished or timed-out polls (safe while hidden so no zombies or
        `.part` files accumulate after switching windows)."""
        now = time.monotonic()
        for ckey, (proc, tmp) in list(self.running.items()):
            if proc.poll() is None:
                if now - self.last.get(ckey, now) > 20:
                    try:
                        proc.kill()
                        proc.wait(timeout=1)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                    del self.running[ckey]
                    tmp.unlink(missing_ok=True)
                    self.failed.add(ckey)
                continue
            del self.running[ckey]
            try:
                if proc.returncode == 0:
                    # Per-process temp names: sidebars of other clients or
                    # servers may poll the same host at the same time.
                    dest = cache_dir() / f"remote-{ckey}.tsv"
                    os.replace(tmp, dest)
                    try:
                        self.own_mtime[ckey] = dest.stat().st_mtime
                    except OSError:
                        pass
                    self.failed.discard(ckey)
                else:
                    tmp.unlink(missing_ok=True)
                    self.failed.add(ckey)
            except OSError:
                tmp.unlink(missing_ok=True)

    def cleanup(self):
        """Kill and reap in-flight polls and remove their temp files on exit."""
        for ckey, (proc, tmp) in list(self.running.items()):
            try:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
            tmp.unlink(missing_ok=True)
        self.running.clear()

    def poll(self):
        """Collect finished polls and start due ones. Never blocks."""
        self.collect()
        now = time.monotonic()
        wall = time.time()
        targets = {conn_key(*t): t for t in self.hosts.values()}
        for ckey, (host, conn) in targets.items():
            if ckey in self.running or now - self.last.get(ckey, -1e9) < REMOTE_EVERY:
                continue
            # Another visible sidebar may have just refreshed the shared cache.
            try:
                mtime = (cache_dir() / f"remote-{ckey}.tsv").stat().st_mtime
                age_s = wall - mtime
                if mtime != self.own_mtime.get(ckey) and age_s < REMOTE_EVERY - 0.5:
                    self.last[ckey] = now - max(0.0, age_s)
                    continue
            except OSError:
                pass
            self.last[ckey] = now
            cache_dir().mkdir(parents=True, exist_ok=True)
            tmp = cache_dir() / f"remote-{ckey}.{os.getpid()}.part"
            with open(tmp, "w") as out:
                proc = subprocess.Popen(
                    ssh_command(conn, poll_command()),
                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )  # fmt: skip
            self.running[ckey] = (proc, tmp)

    def _probe_status(self, pane_id, title, candidates):
        """Throttled pane capture to disambiguate remote session from status bar."""
        if not SOCKET:
            return None
        ck = (pane_id, title, frozenset(candidates))
        now = time.monotonic()
        cached = self.status_cache.get(ck)
        if cached and now - cached[0] < REMOTE_EVERY:
            return cached[1]
        res = tmux("capture-pane", "-p", "-t", pane_id)
        lines = res.stdout.splitlines()
        matched = match_status_line(lines, candidates, title_window(title)) if res.returncode == 0 else None
        if len(self.status_cache) > 64:
            self.status_cache.clear()
        self.status_cache[ck] = (now, matched)
        return matched

    def view(self, panes, now):
        """{local "$s:@w": {host, conn, session, panes, failed[, lost]}} for build().

        A connected ssh/mosh pane is tagged (@vtabs-ssh) with where it is
        connected, so any sidebar, also one started later, can show it as
        disconnected once it exits: until the pane is used again (its screen
        changes after LOST_SETTLE) or it reconnects."""
        out = {}
        live = []
        for p in panes:
            if p["sidebar"]:
                continue
            target = self.hosts.get(p["pane_pid"])
            if target and is_remote_pane(p):
                host, conn = target
                ckey = conn_key(host, conn)
                remote, clients = load_remote(host, now, ckey, clients=True)
                live.append((p, host, conn, ckey, remote, clients))
            elif p.get("@vtabs-ssh") and not is_remote_pane(p):
                if lost := self.lost(p, now):
                    out.setdefault(key(p), lost)
        claimed, resolved = {}, {}
        pane_sizes = {p["pane_id"]: f"{p['pane_width']}x{p['pane_height']}" for p, *_ in live}
        for p, host, conn, ckey, remote, clients in live:
            if p["pane_id"] in resolved:
                continue  # linked window: same pane listed in multiple sessions
            # A tag names its session outright: no title/size/attach guessing,
            # which could pick another session on the same server.
            tag = remote_tag(p)
            sess = (tag or {}).get("argv_session") or pick_session(
                p["pane_title"], remote, clients, f"{p['pane_width']}x{p['pane_height']}", strict=True
            )
            if sess:
                resolved[p["pane_id"]] = sess
                claimed.setdefault(ckey, {}).setdefault(sess, set()).add(p["pane_id"])
        for p, host, conn, ckey, remote, clients in live:
            session = resolved.get(p["pane_id"])
            if session is None and p["pane_id"] not in resolved:
                old = (p.get("@vtabs-ssh", "").split("|", 2) + ["", ""])[:3]
                size = f"{p['pane_width']}x{p['pane_height']}"
                claims = claimed.get(ckey, {})
                session = pick_session(
                    p["pane_title"], remote, clients, size,
                    previous=old[2] if old[1] == ckey and old[2] else None,
                    previous_verified=p.get("@vtabs-ssh-verified") == p.get("@vtabs-ssh"),
                    argv_session=self.argv_sessions.get(p["pane_pid"]),
                    claimed={s: len(pids) for s, pids in claims.items()},
                    claimed_here={s: sum(pane_sizes[i] == size for i in pids) for s, pids in claims.items()},
                    status_probe=self._probe_status,
                    pane_id=p["pane_id"],
                )  # fmt: skip
                resolved[p["pane_id"]] = session
                if session:
                    claimed.setdefault(ckey, {}).setdefault(session, set()).add(p["pane_id"])
            out[key(p)] = {
                "host": host, "conn": conn, "session": session, "panes": remote,
                "failed": ckey in self.failed, "pane": p["pane_id"],
                "activity": None if session else title_window(p["pane_title"]),
            }  # fmt: skip
            # host|key|session: no tab (the snapshot separator); host and key hold no "|"
            tag = "|".join((host, ckey, session or ""))
            # Persist poll evidence across sidebar restarts, bound to this exact
            # connection/session tag. Legacy title-only tags have no evidence.
            verified = tag if session and (
                any(rp["session_name"] == session for rp in (remote or []))
                or p.get("@vtabs-ssh-verified") == tag == p.get("@vtabs-ssh")
            ) else ""
            if (p.get("@vtabs-ssh") != tag or p.get("@vtabs-ssh-lost")
                    or p.get("@vtabs-ssh-verified", "") != verified):
                tmux(
                    "set-option", "-p", "-t", p["pane_id"], "@vtabs-ssh", tag, ";",
                    "set-option", "-p", "-t", p["pane_id"], "@vtabs-ssh-verified", verified, ";",
                    "set-option", "-pu", "-t", p["pane_id"], "@vtabs-ssh-lost",
                )  # fmt: skip
        return out

    def lost(self, p, now):
        """The disconnected view of a tagged pane, or None once it is used again.

        @vtabs-ssh-lost is "FIRST SINCE SETTLED SIZE SCREEN": the first
        sighting (names the kept tree), when settling (re)started, whether a
        baseline was taken LOST_SETTLE after that (the shell's redraw is
        done), and the pane's size and screen then. Only a screen change after that
        baseline, at the same size, is the pane being used. Sidebars observe
        sparsely (hidden ones every HIDDEN_EVERY s), so the baseline is one
        observation, not a deadline.

        Every sidebar runs this from its own snapshot, so each write is a
        compare-and-set against the value that snapshot read: a sidebar with
        an older snapshot cannot overwrite a newer mark."""
        host, ckey, session = (p["@vtabs-ssh"].split("|", 2) + ["", ""])[:3]
        # Size first: a resize reflows the grid (history_size, cursor_y) and
        # the shell redraws its prompt, which is not the pane being used.
        size = f"{p.get('pane_width', '')}x{p.get('pane_height', '')}"
        screen = re.sub(r"[^\w.: -]", "_", " ".join(
            p.get(f, "") for f in ("pane_current_command", "history_size", "history_bytes", "cursor_y", "cursor_x")
        ))  # fmt: skip
        old = p.get("@vtabs-ssh-lost", "")
        first, since, settled, seen_size, seen_screen = (old.split(" ", 4) + [""] * 4)[:5]
        pane, command = p["pane_id"], p["pane_current_command"]
        used = False
        if not (first.isdigit() and since.isdigit()):  # first sighting: keep the tree
            snapshot_tree(ckey, pane, now)
            first = str(now)
            tmux(*set_if(pane, "@vtabs-ssh-lost", old, f"{now} {now} 0 {size} {screen}"))
        elif seen_size != size:  # resized: settle again, same kept tree
            tmux(*set_if(pane, "@vtabs-ssh-lost", old, f"{first} {now} 0 {size} {screen}"))
        elif settled == "1":
            used = seen_screen != screen
        elif command not in SHELLS and (
            command != seen_screen.split(" ", 1)[0] or now - int(since) >= LOST_SETTLE
        ):
            # A program started while settling, or was already running when
            # first seen (a shell's prompt helpers take milliseconds).
            used = True
        elif now - int(since) >= LOST_SETTLE:
            tmux(*set_if(pane, "@vtabs-ssh-lost", old, f"{first} {since} 1 {size} {screen}"))
        elif seen_screen != screen:
            tmux(*set_if(pane, "@vtabs-ssh-lost", old, f"{first} {since} 0 {size} {screen}"))
        if used:
            # Clear the tag first, while the lost mark still proves it current.
            tmux(
                *set_if(pane, "@vtabs-ssh", p["@vtabs-ssh"], "", when=("@vtabs-ssh-lost", old)),
                ";", *set_if(pane, "@vtabs-ssh-lost", old, ""),
            )  # fmt: skip
            return None
        tree = lost_path(pane, first)
        panes = load_remote(host, now, tree.stem.removeprefix("remote-"), stale_ok=True)
        if panes is None:  # copy missing (e.g. no cache then): the host's own
            panes = load_remote(host, now, ckey, stale_ok=True)
        return {
            "host": host, "conn": None, "session": session or None, "failed": False,
            "panes": panes, "lost": True,
        }  # fmt: skip


def sweep_parts(older=300):
    """Remove temp files of polls/scans whose sidebar died mid-write."""
    try:
        for part in cache_dir().glob("*.part"):
            if time.time() - part.stat().st_mtime > older:
                part.unlink(missing_ok=True)
    except OSError:
        pass


def lost_path(pane, at):
    """Where a disconnected pane's tree is kept: per server, pane and sighting,
    named like a host cache so load_remote() reads it."""
    return cache_dir() / f"remote-lost-{_server_id()}-{pane.lstrip('%')}-{at}.tsv"


def snapshot_tree(ckey, pane, at):
    """Copy the host's cache for a pane that just disconnected: another pane
    connected the same way keeps updating the shared one. The first copy
    wins (a hard link fails if one exists). Old copies go."""
    try:
        data = (cache_dir() / f"remote-{ckey}.tsv").read_bytes()
        dest = lost_path(pane, at)
        tmp = dest.with_name(f"{dest.name}.{os.getpid()}.part")
        tmp.write_bytes(data)
        try:
            os.link(tmp, dest)
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
        for old in cache_dir().glob("remote-lost-*.tsv"):
            if at - old.stat().st_mtime > 7 * 86400:
                old.unlink(missing_ok=True)
    except OSError:
        pass


def fmt_escape(text):
    """`text` as a literal inside a tmux format (#, and the , } of #{...})."""
    return text.replace("#", "##").replace(",", "#,").replace("}", "#}")


def set_if(pane, name, old, new, when=None):
    """tmux args setting pane option `name` to `new` only if option
    `when[0]` (default: `name`) still holds `when[1]` (default: `old`). One
    tmux command, so no other client can interleave. Values are escaped: a
    session name can come from a title a remote program set."""
    cond, expect = when or (name, old)
    value = f"#{{?#{{==:#{{{cond}}},{fmt_escape(expect)}}},{fmt_escape(new)},#{{{name}}}}}"
    return ("set-option", "-pF", "-t", pane, name, value)


def remote_select(target, conn, pane=None):
    """Select a remote window (from a remote_target) over the pane's
    connection, and in it remote `pane` if given.

    The host's cache is updated at once, so the highlight follows the click
    in every sidebar (the next poll confirms it) instead of up to
    REMOTE_EVERY seconds later."""
    host, session, wid, _ = parse_remote_target(target)
    mark_remote_active(conn_key(host, conn), session, wid)
    subprocess.Popen(
        ssh_command(conn, f"tmux select-window -t {shlex.quote(session + ':' + wid)}"
                          + (f" ';' select-pane -t {shlex.quote(pane)}" if pane else "")),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )  # fmt: skip


def mark_remote_active(ckey, session, wid):
    """Make `wid` the current window of `session` in a host's cache file."""
    path = cache_dir() / f"remote-{ckey}.tsv"
    try:
        lines = path.read_text().splitlines()
        out = []
        for line in lines:
            values = line.split(SEP)
            fields = LAYOUTS.get(len(values))  # also a cache an older sidebar wrote
            if fields and values[fields.index("session_name")] == session:
                values[fields.index("window_active")] = "1" if values[fields.index("window_id")] == wid else "0"
            out.append(SEP.join(values))
        tmp = path.with_name(f"{path.name}.{os.getpid()}.part")
        tmp.write_text("".join(line + "\n" for line in out))
        os.replace(tmp, path)
    except OSError:
        pass


# ---------------------------------------------------------------- widget


WIDGET_EVERY = 30


class Widget:
    """Runs @vtabs-widget in the background; its lines are shared by all
    sidebars of the server through one cache file, so only the visible one
    runs it and a sidebar coming into view shows current lines at once."""

    def __init__(self):
        self.proc = None
        self.sig = None
        self.started = 0.0
        self.started_at = 0.0
        self._lines_cache = None  # (path_str, ino, mtime_ns, size, cols, lines)

    def command(self):
        cmd = cached_option("@vtabs-widget")
        if cmd == "none":
            return None
        if not cmd:
            bundled = Path(__file__).with_name("vtabs-widget.py")
            return f"python3 {shlex.quote(str(bundled))}" if bundled.exists() else None
        return cmd

    def path(self):
        """One per tmux server."""
        return cache_dir() / f"widget-{_server_id()}.txt"

    def collect(self):
        """Reap a finished or timed-out widget run (safe while hidden).
        Returns True if a run is still active or was just collected."""
        if not self.proc:
            return False
        now = time.monotonic()
        if self.proc.poll() is None:
            if now - self.started > 20:
                # The command runs under sh in its own session: kill the group,
                # not just the shell, or a pipeline's children outlive it.
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                try:
                    self.proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
                try:
                    self.proc.stdout.close()
                except OSError:
                    pass
                self.proc = None
            return True
        proc, self.proc = self.proc, None  # reset first: never retried
        # Non-blocking: a background child of the command may still hold
        # the pipe; take what was written and never wait for it.
        out = b""
        try:
            while chunk := os.read(proc.stdout.fileno(), 65536):
                out += chunk
        except BlockingIOError:
            pass
        proc.stdout.close()
        path = self.path()
        # Published files carry their run's start time as mtime, so a run
        # started later wins whatever order they finish in.
        try:
            stale = path.stat().st_mtime > self.started_at
        except OSError:
            stale = False
        if proc.returncode == 0 and not stale:
            # Per-process temp name: sidebars of other clients or servers
            # may publish at the same moment.
            tmp = path.with_name(f"{path.name}.{os.getpid()}.part")
            try:
                tmp.write_bytes(out)
                os.utime(tmp, (self.started_at, self.started_at))
                os.replace(tmp, path)
            except OSError:
                tmp.unlink(missing_ok=True)
        return True

    def cleanup(self):
        """Kill and reap any in-flight widget process group on sidebar exit."""
        if not self.proc:
            return
        try:
            if self.proc.poll() is None:
                os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            self.proc.stdout.close()
        except OSError:
            pass
        self.proc = None

    def maybe_run(self, state, sig):
        if self.collect():
            return
        now = time.monotonic()
        every = cached_option("@vtabs-widget-interval")
        every = int(every) if every.isdigit() else WIDGET_EVERY
        if sig == self.sig and now - self.started < every:
            return
        cmd = self.command()
        if not cmd:
            return
        cache_dir().mkdir(parents=True, exist_ok=True)
        self.sig, self.started, self.started_at = sig, now, time.time()
        self.proc = subprocess.Popen(
            cmd, shell=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )  # fmt: skip
        os.set_blocking(self.proc.stdout.fileno(), False)
        try:
            self.proc.stdin.write(json.dumps(state).encode())
            self.proc.stdin.close()
        except OSError:
            pass

    def lines(self, cols):
        if self.command() is None:
            return []
        path = self.path()
        try:
            st = path.stat()
            ck = (str(path), st.st_ino, st.st_mtime_ns, st.st_size, cols)
            if self._lines_cache is not None and self._lines_cache[:5] == ck:
                return self._lines_cache[5]
            text = path.read_text(errors="replace")
        except OSError:
            return []
        parsed = [sgr_segments(" " + line, cols) for line in text.splitlines()[:6]]
        self._lines_cache = (*ck, parsed)
        return parsed


SGR = re.compile(r"\x1b\[([0-9;]*)m")


def sgr_segments(line, cols):
    """A line with SGR colour codes as (text, sgr) segments, clipped to cols."""
    segs, sgr, pos, used = [], "", 0, 0
    for m in list(SGR.finditer(line)) + [None]:
        text = line[pos : m.start() if m else len(line)]
        text = re.sub(r"[\x00-\x1f\x7f]", "", text)  # no other controls
        if text and used < cols:
            text = clip(text, cols - used)
            segs.append((text, sgr))
            used += cells(text)
        if m:
            codes = m.group(1)
            sgr = "" if codes in ("", "0") else codes.removeprefix("0;")
            pos = m.end()
    return segs


def widget_state(panes, me, remotes, now):
    """What the widget command gets on stdin."""
    wins, seen_remote = [], set()
    for wid, wpanes in windows(panes, per_session=True).items():
        info = window_info(wpanes)
        if not info:
            continue
        first = wpanes[0]
        # A live session only: @cc-* outlive Claude until SessionEnd clears them.
        rep = next((p for p in wpanes if not p["sidebar"] and p.get("@cc-model")
                    and p.get("@agent-state")), None)  # fmt: skip
        wins.append({
            "target": wid, "session": first["session_name"], "index": first["window_index"],
            "label": info["label"], "state": info["state"], "since": info["since"],
            "host": None,
            "claude": rep and {
                "model": rep.get("@cc-model", ""), "context_pct": rep.get("@cc-ctx", ""),
                "cost_usd": rep.get("@cc-cost", ""), "cache_expires_at": rep.get("@cc-cache-exp", ""),
            },
        })  # fmt: skip
        if wid in remotes and remotes[wid]["panes"] and not remotes[wid].get("lost"):
            for rwid, rpanes in windows(remotes[wid]["panes"], per_session=True).items():
                rinfo = window_info(rpanes)
                # Two local windows on one host share its panes: list once.
                once = (remotes[wid]["host"], remotes[wid]["conn"], rwid)
                if rinfo and once not in seen_remote:
                    seen_remote.add(once)
                    wins.append({
                        "target": remote_target(remotes[wid]["host"], rpanes[0], wid),
                        "session": rpanes[0]["session_name"], "index": rpanes[0]["window_index"],
                        "label": rinfo["label"], "state": rinfo["state"], "since": rinfo["since"],
                        "host": remotes[wid]["host"], "claude": None,
                    })  # fmt: skip
    return {
        "now": now, "width": int(me["pane_width"]),
        "limits": {
            "seven_day_pct": cached_option("@cc-7d"),
            "seven_day_resets_at": cached_option("@cc-7d-reset"),
        },
        "windows": wins,
    }  # fmt: skip


SHARED_FRESH = 10  # seconds a visible sidebar's published remotes stay usable


_SHARED_READ_CACHE = None  # (path_str, ino, mtime_ns, size, found)


class Shared:
    """What the visible sidebar knows that every sidebar shows.

    A hidden sidebar's last frame is what tmux shows the moment its window is
    selected, before that sidebar can react. So the visible sidebar (a) shares
    its view of remote hosts (one source: hidden ones would otherwise each
    resolve hosts and sessions on their own, and could disagree), and (b)
    wakes every other sidebar when anything they show changed (states,
    labels, ages, remotes, widget, ports), so they repaint while hidden. A
    switch then shows a current frame instead of one that changes a moment
    later."""

    def __init__(self):
        self.sig = None
        self.written = None
        self.written_at = 0.0

    @staticmethod
    def path():
        return cache_dir() / f"remotes-{_server_id()}.json"

    @classmethod
    def read(cls, now):
        """The published remotes, or None if no sidebar is visible to keep
        them current."""
        global _SHARED_READ_CACHE
        try:
            path = cls.path()
            st = path.stat()
            if now - st.st_mtime > SHARED_FRESH:
                return None
            ck = (str(path), st.st_ino, st.st_mtime_ns, st.st_size)
            if _SHARED_READ_CACHE is not None and _SHARED_READ_CACHE[:4] == ck:
                return _SHARED_READ_CACHE[4]
            found = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        for info in found.values():  # JSON made the ssh args a list
            if info.get("conn") is not None:
                info["conn"] = tuple(info["conn"])
        _SHARED_READ_CACHE = (*ck, found)
        return found

    def publish_remotes(self, remotes):
        """Write remotes to the shared cache only when changed; otherwise bump mtime."""
        data = json.dumps(remotes, sort_keys=True)
        mono = time.monotonic()
        path = self.path()
        if data != self.written:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.part")
            tmp.write_text(data)
            os.replace(tmp, path)
            self.written, self.written_at = data, mono
        elif mono - self.written_at > SHARED_FRESH / 2:
            try:
                os.utime(path, None)
                self.written_at = mono
            except OSError:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(f"{path.name}.{os.getpid()}.part")
                tmp.write_text(data)
                os.replace(tmp, path)
                self.written, self.written_at = data, mono

    def publish(self, bar, now):
        self.publish_remotes(bar.remotes)
        sig = shown_signature(bar.panes, bar.remotes, bar.widget, bar.procs, now)
        if sig != self.sig:
            if self.sig is not None:
                wake_others(bar.panes, bar.me["window_id"])
            self.sig = sig


def own_signature(panes, me, remotes, cols, rows, visible, focused):
    """What one sidebar shows on top of shown_signature(): its own row, and in
    a window with an ssh pane which side has the highlight."""
    remote = remotes.get(key(me))
    return (me["session_id"], me["window_id"], cols, rows, visible, focused,
            bool(remote) and ssh_focused(panes, remote))


def shown_signature(panes, remotes, widget, procs, now):
    """Everything a sidebar shows apart from which row is its own: changes
    to this are what hidden sidebars must repaint for."""
    fresh = recent_fresh()
    wins = []
    for wid, wpanes in windows(panes, per_session=True).items():
        info = row_info(wpanes)
        if info:
            first = wpanes[0]
            wins.append((
                wid, first["session_name"], first["window_index"], first["window_bell_flag"],
                info["label"], info["state"], info["extra"], info["harness"], info["shell"], info["ref"],
                age(info["since"], now) if info["state"] else "",
                recent_key(info["state"], info["since"], now, fresh), first.get("tier", ""), info.get("behind", ""),
            ))  # fmt: skip
    remote = {}
    for wid, info in sorted(remotes.items()):
        shown_sess = info["session"]
        rows = [
            (p["session_name"], p["window_id"], p["window_index"], p["window_active"],
             p.get("pane_active", ""), pane_label(p), state_of(p),
             age(p.get("@agent-state-since", ""), now), harness(p), shown_ref(p),
             recent_key(state_of(p), p.get("@agent-state-since", ""), now, fresh))
            for p in info.get("panes") or []
            if not p["sidebar"] and p["session_name"] == shown_sess
        ]  # fmt: skip
        remote[wid] = (info["host"], shown_sess, info.get("activity"), info.get("lost"), info.get("failed"), rows)
    elsewhere = remote_elsewhere(remotes)
    return json.dumps([wins, remote, elsewhere, widget, procs], sort_keys=True, default=str)


def recent_key(state, since, now, fresh):
    """A window's part in the recent strip, for shown_signature(): its exact
    since while listed (the strip is ordered by it: a second finish within
    the same age bucket reorders it), else nothing, so windows outside the
    strip repaint no more often than before."""
    return since if is_recent(state, since, now, fresh) else ""


def wake_others(panes, own_window):
    """Wake every sidebar but this window's (one tmux call)."""
    args = []
    for wid in sorted({p["window_id"] for p in panes if p["sidebar"]} - {own_window}):
        args += ["wait-for", "-S", f"vtabs-{wid}", ";"]
    if args:
        tmux(*args[:-1])


# ---------------------------------------------------------------- hub & pane shim

# Tiny POSIX C pane client (~0.7 MB RSS vs ~25 MB per Python interpreter).
# Holds the pane's PTY open, puts it in raw/mouse/focus mode, relays stdin and
# SIGWINCH to the single per-server `vtabs.py hub` over a Unix socket, writes
# rendered ANSI frames straight to stdout, logs SIGHUP/SIGTERM to
# sidebar-exits.log, and auto-reconnects (spawning a fresh hub) if the hub
# restarts. Falls back to pure Python if no C compiler is available.
PANE_SHIM_C = r"""
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t g_exit_sig = 0;
static int g_winch_w = -1;

static void on_exit_sig(int sig) {
    g_exit_sig = sig;
}

static void on_winch(int sig) {
    (void)sig;
    if (g_winch_w >= 0) {
        char b = 1;
        ssize_t r = write(g_winch_w, &b, 1);
        (void)r;
    }
}

static double mono_now(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) == 0)
        return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
    return (double)time(NULL);
}

static int write_all(int fd, const char *buf, size_t len) {
    size_t off = 0;
    while (off < len) {
        if (g_exit_sig) return -1;
        ssize_t n = write(fd, buf + off, len - off);
        if (n > 0) {
            off += (size_t)n;
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            struct pollfd pfd = { .fd = fd, .events = POLLOUT, .revents = 0 };
            int pr = poll(&pfd, 1, 200);
            if (pr < 0 && errno == EINTR) continue;
            if (pr <= 0) return -1;
            continue;
        }
        return -1;
    }
    return 0;
}

static void log_exit(const char *exit_log, const char *pane, int sig) {
    if (!exit_log || !exit_log[0]) return;
    char lock_path[1024];
    const char *slash = strrchr(exit_log, '/');
    if (slash && (size_t)(slash - exit_log) < sizeof(lock_path) - 32) {
        size_t dlen = (size_t)(slash - exit_log);
        memcpy(lock_path, exit_log, dlen);
        memcpy(lock_path + dlen, "/sidebar-exits.lock", 20);
    } else {
        snprintf(lock_path, sizeof(lock_path), "sidebar-exits.lock");
    }
    int lfd = open(lock_path, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (lfd >= 0) {
        for (int i = 0; i < 20; i++) {
            if (flock(lfd, LOCK_EX | LOCK_NB) == 0) break;
            usleep(10000);
        }
    }
    int fd = open(exit_log, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) {
        time_t now = time(NULL);
        struct tm tm_now;
        localtime_r(&now, &tm_now);
        char ts[32];
        strftime(ts, sizeof(ts), "%Y-%m-%d %H:%M:%S", &tm_now);
        const char *sname = sig == SIGHUP ? "SIGHUP" : (sig == SIGTERM ? "SIGTERM" : "SIGNAL");
        char line[256];
        int len = snprintf(line, sizeof(line), "%s %s pid=%ld signal %s\n",
                           ts, pane, (long)getpid(), sname);
        if (len > 0) {
            ssize_t r = write(fd, line, (size_t)len);
            (void)r;
        }
        close(fd);
    }
    if (lfd >= 0) {
        flock(lfd, LOCK_UN);
        close(lfd);
    }
}

static void get_size(int *cols, int *rows) {
    struct winsize ws;
    if (ioctl(0, TIOCGWINSZ, &ws) == 0 && ws.ws_col > 0 && ws.ws_row > 0) {
        *cols = ws.ws_col;
        *rows = ws.ws_row;
    } else {
        *cols = 32;
        *rows = 24;
    }
}

static void spawn_hub(const char *py, const char *vtabs_py, const char *tmux_sock) {
    pid_t p1 = fork();
    if (p1 < 0) return;
    if (p1 == 0) {
        setsid();
        pid_t p2 = fork();
        if (p2 == 0) {
            int dn = open("/dev/null", O_RDWR);
            if (dn >= 0) {
                dup2(dn, 0);
                dup2(dn, 1);
                dup2(dn, 2);
                if (dn > 2) close(dn);
            }
            execlp(py, py, vtabs_py, tmux_sock, "hub", (char *)NULL);
            _exit(127);
        }
        _exit(0);
    }
    int st;
    while (waitpid(p1, &st, 0) < 0 && errno == EINTR) {}
}

static int try_connect(const char *hub_sock) {
    struct stat st;
    if (lstat(hub_sock, &st) != 0 || !S_ISSOCK(st.st_mode) || st.st_uid != geteuid()) {
        return -1;
    }
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(hub_sock) >= sizeof(addr.sun_path)) {
        close(fd);
        return -1;
    }
    strncpy(addr.sun_path, hub_sock, sizeof(addr.sun_path) - 1);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(fd);
        return -1;
    }
    int fl = fcntl(fd, F_GETFL, 0);
    if (fl >= 0) fcntl(fd, F_SETFL, fl | O_NONBLOCK);
    return fd;
}

int main(int argc, char **argv) {
    if (argc < 6) return 2;
    const char *vtabs_py = argv[1];
    const char *tmux_sock = argv[2];
    const char *hub_sock = argv[3];
    const char *exit_log = argv[4];
    const char *py_exe = argv[5];
    const char *pane = getenv("TMUX_PANE");
    if (!pane || !pane[0]) return 1;

    int wpipe[2];
    if (pipe(wpipe) != 0) return 1;
    for (int i = 0; i < 2; i++) {
        int fl = fcntl(wpipe[i], F_GETFL, 0);
        if (fl >= 0) fcntl(wpipe[i], F_SETFL, fl | O_NONBLOCK);
        fcntl(wpipe[i], F_SETFD, FD_CLOEXEC);
    }
    g_winch_w = wpipe[1];

    signal(SIGPIPE, SIG_IGN);
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_exit_sig;
    sigaction(SIGHUP, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    sa.sa_handler = on_winch;
    sigaction(SIGWINCH, &sa, NULL);

    static const char init_seq[] =
        "\x1b]2;vtabs\x1b\\\x1b[?25l\x1b[?7l\x1b[?1000h\x1b[?1006h\x1b[?1004h\x1b[r\x1b[2J";
    write_all(1, init_seq, sizeof(init_seq) - 1);

    struct termios attrs;
    if (tcgetattr(0, &attrs) == 0) {
        attrs.c_lflag &= (tcflag_t)~(ECHO | ICANON | ISIG);
        tcsetattr(0, TCSANOW, &attrs);
    }
    int fl0 = fcntl(0, F_GETFL, 0);
    if (fl0 >= 0) fcntl(0, F_SETFL, fl0 | O_NONBLOCK);

    int hub_fd = -1;
    double last_spawn = -10.0;
    int retry_ms = 25;
    int connect_tries = 0;
    char buf[16384];

    for (;;) {
        if (g_exit_sig) {
            log_exit(exit_log, pane, g_exit_sig);
            _exit(128 + g_exit_sig);
        }
        if (hub_fd < 0) {
            hub_fd = try_connect(hub_sock);
            if (hub_fd >= 0) {
                retry_ms = 25;
                connect_tries = 0;
                int cols, rows;
                get_size(&cols, &rows);
                char hello[128];
                int n = snprintf(hello, sizeof(hello), "P %s %d %d\n", pane, cols, rows);
                if (n <= 0 || write_all(hub_fd, hello, (size_t)n) < 0) {
                    close(hub_fd);
                    hub_fd = -1;
                }
            } else {
                /* Wait briefly on startup before spawning a hub: ensure() already
                   started one, so 20+ newly split panes avoid racing to boot 20 Pythons. */
                connect_tries++;
                double now = mono_now();
                if (connect_tries >= 4 && now - last_spawn >= 1.0) {
                    last_spawn = now;
                    spawn_hub(py_exe, vtabs_py, tmux_sock);
                }
                struct pollfd pfds[2] = {
                    { .fd = 0, .events = POLLIN, .revents = 0 },
                    { .fd = wpipe[0], .events = POLLIN, .revents = 0 },
                };
                int pr = poll(pfds, 2, retry_ms);
                if (retry_ms < 250) retry_ms = retry_ms < 50 ? 50 : retry_ms * 2;
                if (pr > 0) {
                    if (pfds[0].revents & (POLLIN | POLLHUP)) {
                        ssize_t r = read(0, buf, sizeof(buf));
                        if (r == 0) _exit(0);
                    }
                    if (pfds[1].revents & POLLIN) {
                        ssize_t r = read(wpipe[0], buf, sizeof(buf));
                        (void)r;
                    }
                }
                continue;
            }
        }

        struct pollfd pfds[3] = {
            { .fd = 0, .events = POLLIN, .revents = 0 },
            { .fd = wpipe[0], .events = POLLIN, .revents = 0 },
            { .fd = hub_fd, .events = POLLIN, .revents = 0 },
        };
        int pr = poll(pfds, 3, 2000);
        if (g_exit_sig) {
            log_exit(exit_log, pane, g_exit_sig);
            _exit(128 + g_exit_sig);
        }
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (pr == 0) continue;

        if (pfds[2].revents & (POLLIN | POLLHUP | POLLERR)) {
            for (;;) {
                ssize_t n = read(hub_fd, buf, sizeof(buf));
                if (n > 0) {
                    char *eot = memchr(buf, 4, (size_t)n);
                    if (eot) {
                        if (eot > buf) write_all(1, buf, (size_t)(eot - buf));
                        _exit(0);
                    }
                    write_all(1, buf, (size_t)n);
                    continue;
                }
                if (n < 0 && errno == EINTR) continue;
                if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) break;
                close(hub_fd);
                hub_fd = -1;
                break;
            }
        }
        if (pfds[0].revents & (POLLIN | POLLHUP)) {
            for (;;) {
                ssize_t n = read(0, buf, 4096);
                if (n > 0) {
                    if (hub_fd >= 0) {
                        char hdr[32];
                        int hlen = snprintf(hdr, sizeof(hdr), "I %zd\n", n);
                        if (hlen <= 0 || write_all(hub_fd, hdr, (size_t)hlen) < 0 ||
                            write_all(hub_fd, buf, (size_t)n) < 0) {
                            close(hub_fd);
                            hub_fd = -1;
                        }
                    }
                    continue;
                }
                if (n == 0) _exit(0);
                if (errno == EINTR) continue;
                break;
            }
        }
        if (pfds[1].revents & POLLIN) {
            while (read(wpipe[0], buf, sizeof(buf)) > 0) {}
            if (hub_fd >= 0) {
                int cols, rows;
                get_size(&cols, &rows);
                char msg[64];
                int mlen = snprintf(msg, sizeof(msg), "R %d %d\n", cols, rows);
                if (mlen <= 0 || write_all(hub_fd, msg, (size_t)mlen) < 0) {
                    close(hub_fd);
                    hub_fd = -1;
                }
            }
        }
    }
    return 0;
}
"""
_PANE_SHIM_HASH = hashlib.sha1(PANE_SHIM_C.encode()).hexdigest()[:10]


def _ensure_private_dir(path):
    """Ensure `path` exists as a mode-0700 directory owned by this user; else None."""
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = path.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
            return None
        if st.st_mode & 0o077:
            os.chmod(path, 0o700)
            st = path.lstat()
            if st.st_mode & 0o077:
                return None
        return path
    except OSError:
        return None


def hub_socket_path():
    """Unix socket path for the per-server vtabs hub (respecting sun_path limit
    and never placing a socket directly in a world-writable temp dir)."""
    path = cache_dir() / f"hub-{_server_id()}.sock"
    if len(os.fsencode(path)) < 100:
        return path
    digest = hashlib.sha1(os.fsencode(path)).hexdigest()[:12]
    uid = os.geteuid()
    candidates = []
    if xdg_rt := os.environ.get("XDG_RUNTIME_DIR"):
        candidates.append(Path(xdg_rt) / "tmux-vtabs")
    candidates.append(Path(tempfile.gettempdir()) / f"tmux-vtabs-{uid}")
    candidates.append(Path("/tmp") / f"tmux-vtabs-{uid}")
    for base in candidates:
        cand = base / f"h-{digest}.sock"
        if len(os.fsencode(cand)) < 100 and _ensure_private_dir(base) is not None:
            return cand
    return path


def pane_shim_path():
    """Compile and cache the tiny C pane client once per cache_dir; None if no cc."""
    if os.environ.get("VTABS_NO_SHIM") == "1":
        return None
    directory = cache_dir()
    binary = directory / f"vtabs-pane-{_PANE_SHIM_HASH}"
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary
    cc = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    if not cc:
        return None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        src = directory / f"vtabs-pane-{_PANE_SHIM_HASH}.{os.getpid()}.c"
        tmp = directory / f"vtabs-pane-{_PANE_SHIM_HASH}.{os.getpid()}.tmp"
        src.write_text(PANE_SHIM_C)
        try:
            res = subprocess.run(
                [cc, "-O2", "-o", str(tmp), str(src)],
                capture_output=True, text=True, timeout=20,
            )
            if res.returncode != 0:
                tmp.unlink(missing_ok=True)
                return None
            os.chmod(tmp, 0o755)
            os.replace(tmp, binary)
            for old in directory.glob("vtabs-pane-*"):
                if old != binary and not old.name.endswith((".c", ".tmp")):
                    old.unlink(missing_ok=True)
            return binary
        finally:
            src.unlink(missing_ok=True)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _owned_socket(path):
    """True only if `path` is a Unix socket owned by this user."""
    try:
        st = Path(path).lstat()
        return stat.S_ISSOCK(st.st_mode) and st.st_uid == os.geteuid()
    except OSError:
        return False


def wake_hub():
    """Poke the running hub over its Unix socket; True if delivered."""
    sock_path = hub_socket_path()
    if not _owned_socket(sock_path):
        return False
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(0.2)
        s.connect(str(sock_path))
        s.sendall(b"W\n")
        return True
    except OSError:
        return False
    finally:
        s.close()


def ensure_hub():
    """Start the per-server hub in the background if it is not already listening."""
    if wake_hub():
        return
    try:
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), SOCKET, "hub"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


class HubProcs:
    """In-process background thread running ps + lsof in parallel (no Python startup
    and no extra `tmux list-panes` call)."""

    def __init__(self, wake_fd):
        self.wake_fd = wake_fd
        self.lock = threading.Lock()
        self.running = False
        self.started = -1e9
        self.mtime = 0.0
        self.data = {}

    def maybe_run(self, panes):
        now = time.monotonic()
        with self.lock:
            if self.running or now - self.started < PROC_EVERY:
                return
            self.running = True
            self.started = now
        pane_map = {p["pane_pid"]: p["pane_id"] for p in panes if p.get("pane_pid")}
        t = threading.Thread(target=self._scan, args=(pane_map,), daemon=True)
        t.start()

    def _scan(self, pane_map):
        def start(argv):
            try:
                return subprocess.Popen(
                    argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                )
            except OSError:
                return None

        def finish(proc):
            if proc is None:
                return ""
            try:
                out, _ = proc.communicate(timeout=10)
                return out
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                return ""
            except OSError:
                return ""

        try:
            ps_p = start(["ps", "-ax", "-o", "pid=,ppid=,stat=,args="])
            lsof_p = start(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "pn"])
            agents_p = start(AGENTS_PS)
            ps_out = finish(ps_p)
            lsof_out = finish(lsof_p)
            agents_out = finish(agents_p)
            found = pane_procs(ps_out, lsof_out, pane_map)
            publish_scan(found, pane_agents(agents_out, pane_map) if agents_out.strip() else None)
            with self.lock:
                self.data = found
                self.mtime = time.time()
            try:
                os.write(self.wake_fd, b"p")
            except OSError:
                pass
        except Exception:
            note_error()
        finally:
            with self.lock:
                self.running = False

    def view(self, now):
        with self.lock:
            if self.mtime and now - self.mtime <= PROC_STALE:
                return self.data, self.mtime
            return {}, 0.0


class HubClient:
    """One connected sidebar pane client managed by the hub."""

    def __init__(self, sock):
        self.sock = sock
        self.fd = sock.fileno()
        self.pane_id = None
        self.cols = 32
        self.rows = 24
        self.bar = None
        self.inbuf = bytearray()
        self.want_bytes = 0
        self.outbuf = bytearray()
        self.next_frame = None
        self.last_frame = None
        self.last_me_key = None
        self.pending_since = 0.0
        self.styled = False

    def queue(self, payload):
        """Non-blocking send of a complete frame. Never truncates an in-flight
        frame mid-sequence: if a previous frame is still draining, replaces the
        single pending next-frame slot so stale frames coalesce at a boundary."""
        if not self.outbuf:
            self.outbuf.extend(payload)
        else:
            self.next_frame = payload
        return self.flush()

    def flush(self):
        while self.outbuf or self.next_frame is not None:
            if not self.outbuf:
                self.outbuf.extend(self.next_frame)
                self.next_frame = None
            try:
                sent = self.sock.send(self.outbuf)
            except BlockingIOError:
                return True
            except OSError:
                return False
            if sent <= 0:
                return False
            del self.outbuf[:sent]
        return True


def hub():
    """Single per-tmux-server daemon that polls tmux once and pushes frames
    to all thin sidebar pane clients over a Unix domain socket."""
    global _TMUX_PANE_CTX
    cache_dir().mkdir(parents=True, exist_ok=True)
    lock_path = cache_dir() / f"hub-{_server_id()}.lock"
    lock_fh = open(lock_path, "a")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_fh.close()
        return

    sock_path = hub_socket_path()
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        sock_path.unlink(missing_ok=True)
    except OSError:
        pass

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.setblocking(False)
    try:
        server.bind(str(sock_path))
        os.chmod(sock_path, 0o600)
        server.listen(128)
    except OSError:
        server.close()
        lock_fh.close()
        return

    stop = False

    def on_stop(_sig, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    # Never let whichever pane spawned the hub bias client resolution for other sessions.
    os.environ.pop("TMUX_PANE", None)

    wake_r, wake_w = os.pipe()
    for fd in (wake_r, wake_w):
        fcntl.fcntl(fd, fcntl.F_SETFL, os.O_NONBLOCK)

    remotes = Remotes()
    widget = Widget()
    common = Shared()
    scan = HubProcs(wake_w)
    at_shell = {}
    watching = False
    clients = {}  # fd -> HubClient
    panes = []
    remotes_view = {}
    procs_data = {}
    last_shared_sig = None
    last_sweep = time.monotonic()
    empty_since = None
    waiter = None
    waiter_retry_at = 0.0
    any_visible = True
    poll_now = True
    next_poll = 0.0
    recent = RecentOrder()
    last_key = -HOLD_ORDER  # monotonic time of the last input in a sidebar
    try:
        restore_sort()
    except Exception:
        note_error()

    def start_waiter():
        nonlocal waiter, waiter_retry_at
        if waiter is not None and waiter.poll() is None:
            return
        if time.monotonic() < waiter_retry_at:
            return
        try:
            waiter = subprocess.Popen(
                [TMUX_BIN, "-S", SOCKET, "wait-for", "vtabs-wake"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except OSError:
            waiter = None
            waiter_retry_at = time.monotonic() + 2.0

    def drop_client(fd):
        c = clients.pop(fd, None)
        if c:
            try:
                c.sock.close()
            except OSError:
                pass

    def refresh_snapshot():
        """Fetch panes once; returns True if server alive, False if server gone."""
        nonlocal panes
        try:
            panes = snapshot()
            if sort_mode() == "recent":
                walking = time.monotonic() - last_key < HOLD_ORDER and any(
                    p["sidebar"] and p["pane_active"] == "1" and p["window_active"] == "1"
                    and p["session_attached"] != "0" for p in panes
                )  # fmt: skip
                panes = recent.apply(panes, remotes_view, int(time.time()), hold=walking)
            else:
                recent.reset()
            return True
        except subprocess.TimeoutExpired:
            note_error()
            return True
        except SystemExit as e:
            if server_gone(str(e)):
                return False
            note_error()
            return True
        except Exception:
            note_error()
            return True

    def style_new_clients():
        unstyled = [c for c in clients.values() if c.pane_id and not c.styled]
        if not unstyled:
            return
        refresh_options(force=True)
        is_on = cached_option("@vtabs-enabled") == "on" or bool(cached_option("@vtabs-suspended"))
        if not is_on:
            kill_args = []
            for c in list(unstyled):
                c.queue(b"\x04")
                kill_args += ["kill-pane", "-t", c.pane_id, ";"]
                c.styled = True
            if kill_args:
                try:
                    tmux(*kill_args[:-1])
                except Exception:
                    pass
            return
        cmds = []
        for c in unstyled:
            p = c.pane_id
            cmds.extend([
                ("set-option", "-p", "-t", p, "@vtabs", "1"),
                ("set-option", "-p", "-t", p, "window-style", "bg=colour233"),
                ("set-option", "-p", "-t", p, "window-active-style", "bg=colour233"),
            ])
            c.styled = True
        if cmds:
            try:
                _tmux_batch(cmds)
            except Exception:
                for c in unstyled:
                    c.styled = False
                note_error()

    def handle_input(c, data):
        global _TMUX_PANE_CTX
        nonlocal poll_now, last_key
        if c.bar is None:
            return
        last_key = time.monotonic()
        prev_ctx = _TMUX_PANE_CTX
        _TMUX_PANE_CTX = c.pane_id
        try:
            if not panes or c.bar.me is None:
                refresh_snapshot()
                c.bar.panes = panes
                c.bar.me = own_record(panes, c.pane_id)
                c.bar.remotes = remotes_view
                c.bar.procs = procs_data
                c.bar.widget = widget.lines(max(c.cols - 1, 1))
            if c.bar.me is None:
                return
            c.bar.keys(data)
            c.pending_since = time.monotonic() if c.bar.pending.endswith(b"\x1b") else 0.0
            if not c.bar.pending:
                poll_now = True
        except Exception:
            c.bar.pending = b""
            c.pending_since = 0.0
            note_error()
        finally:
            _TMUX_PANE_CTX = prev_ctx

    def process_client_buf(c):
        nonlocal poll_now
        while True:
            if c.want_bytes > 0:
                if len(c.inbuf) < c.want_bytes:
                    return True
                data = bytes(c.inbuf[: c.want_bytes])
                del c.inbuf[: c.want_bytes]
                c.want_bytes = 0
                handle_input(c, data)
                continue
            nl = c.inbuf.find(b"\n")
            if nl < 0:
                if len(c.inbuf) > 65536:
                    return False
                return True
            line = bytes(c.inbuf[:nl]).decode("utf-8", errors="replace").strip()
            del c.inbuf[: nl + 1]
            if not line:
                continue
            if line == "W":
                poll_now = True
                return False  # one-shot wake ping
            parts = line.split()
            tag = parts[0]
            if tag == "P" and len(parts) >= 4:
                c.pane_id = parts[1]
                c.cols = int(parts[2]) if parts[2].isdigit() else 32
                c.rows = int(parts[3]) if parts[3].isdigit() else 24
                c.bar = Sidebar(c.pane_id)
                c.last_frame = None
                c.last_me_key = None
                poll_now = True
            elif tag == "R" and len(parts) >= 3:
                if parts[1].isdigit():
                    c.cols = int(parts[1])
                if parts[2].isdigit():
                    c.rows = int(parts[2])
                c.last_frame = None
                poll_now = True
            elif tag == "I" and len(parts) >= 2 and parts[1].isdigit():
                n = int(parts[1])
                if 0 < n <= 65536:
                    c.want_bytes = n
                else:
                    return False

    try:
        start_waiter()
        while not stop:
            now_mono = time.monotonic()
            # Flush any pending lone Escape after 50 ms.
            for c in list(clients.values()):
                if c.bar and c.bar.pending and c.pending_since and now_mono - c.pending_since >= 0.05:
                    prev_ctx = _TMUX_PANE_CTX
                    _TMUX_PANE_CTX = c.pane_id
                    try:
                        c.bar.keys(b"", flush=True)
                    except Exception:
                        c.bar.pending = b""
                        note_error()
                    finally:
                        _TMUX_PANE_CTX = prev_ctx
                    c.pending_since = 0.0
                    poll_now = True

            if poll_now or now_mono >= next_poll:
                poll_now = False
                try:
                    style_new_clients()
                    if not refresh_snapshot():
                        break
                    now = int(time.time())
                    registered = [c for c in clients.values() if c.pane_id]
                    refresh_options(force=not registered)
                    is_enabled = (
                        cached_option("@vtabs-enabled") == "on"
                        or bool(cached_option("@vtabs-suspended"))
                    )
                    if not registered:
                        if not is_enabled or not any(p["sidebar"] for p in panes):
                            if empty_since is None:
                                empty_since = now_mono
                            if not is_enabled or now_mono - empty_since > 10.0:
                                break
                        else:
                            empty_since = None
                    else:
                        empty_since = None

                    any_visible = any(
                        p["sidebar"] and p["window_active"] == "1" and p["session_attached"] != "0"
                        for p in panes
                    )
                    if any_visible:
                        mark_seen(panes)
                    try:
                        if any_visible:
                            remotes.discover(panes)
                            remotes.poll()
                            remotes_view = remotes.view(panes, now)
                            common.publish_remotes(remotes_view)
                        else:
                            remotes.collect()
                    except Exception:
                        note_error()
                    try:
                        if any_visible:
                            vis_me = next(
                                (p for p in panes if p["sidebar"] and p["window_active"] == "1" and p["session_attached"] != "0"),
                                None,
                            )
                            if vis_me is not None:
                                state = widget_state(panes, vis_me, remotes_view, now)
                                wsig = json.dumps([state["windows"], state["width"]], sort_keys=True)
                                widget.maybe_run(state, wsig)
                        else:
                            widget.collect()
                    except Exception:
                        note_error()
                    try:
                        if any_visible:
                            scan.maybe_run(panes)
                        procs_data, procs_mtime = scan.view(now)
                    except Exception:
                        note_error()
                        procs_mtime = 0.0
                    try:
                        if any_visible:
                            if not watching:
                                at_shell.clear()
                            clear_stale(panes, now, at_shell, procs_data, procs_mtime)
                        watching = any_visible
                    except Exception:
                        note_error()
                    try:
                        if is_enabled:
                            heal(panes, now)
                        if any_visible and now_mono - last_sweep > 300:
                            last_sweep = now_mono
                            sweep_parts()
                    except Exception:
                        note_error()

                    # Render only clients whose inputs actually changed.
                    pane_by_id = {}
                    for p in panes:
                        pid = p["pane_id"]
                        prev = pane_by_id.get(pid)
                        if prev is None or (p["window_active"] == "1", p["session_attached"] != "0") > (
                            prev["window_active"] == "1", prev["session_attached"] != "0"
                        ):
                            pane_by_id[pid] = p

                    wlines_cache = {}

                    def wlines_for(cols):
                        key_w = max(cols - 1, 1)
                        if key_w not in wlines_cache:
                            wlines_cache[key_w] = widget.lines(key_w)
                        return wlines_cache[key_w]

                    sample_cols = max((c.cols for c in registered), default=32)
                    shared_sig = shown_signature(
                        panes, remotes_view, wlines_for(sample_cols), procs_data, now
                    )
                    sig_changed = shared_sig != last_shared_sig

                    # Sidebars on screen first, sent before the hidden ones
                    # are drawn: a switch shows the new frame without waiting
                    # for every other sidebar's repaint (~48 on a busy server).
                    def pane_seen(c):
                        me = pane_by_id.get(c.pane_id)
                        return bool(me) and me["window_active"] == "1" and me["session_attached"] != "0"

                    ordered = sorted(registered, key=lambda c: not pane_seen(c))
                    with render_pass():
                        for i, c in enumerate(ordered):
                            if i and pane_seen(ordered[i - 1]) and not pane_seen(c):
                                for shown in ordered[:i]:
                                    if shown.fd in clients and not shown.flush():
                                        drop_client(shown.fd)
                            me = pane_by_id.get(c.pane_id)
                            if me is None or c.fd not in clients:
                                continue
                            c.bar.panes = panes
                            c.bar.me = me
                            c.bar.remotes = remotes_view
                            c.bar.procs = procs_data
                            cols, rows_h = c.bar.size()
                            c.cols, c.rows = cols, rows_h
                            wlines = wlines_for(cols)
                            c.bar.widget = wlines
                            vis = c.bar.visible()
                            foc = c.bar.focused()
                            me_key = own_signature(panes, me, remotes_view, cols, rows_h, vis, foc)
                            if c.last_frame is not None and not sig_changed and me_key == c.last_me_key:
                                continue
                            rows = build(
                                panes, me, cols, rows_h, foc, now, remotes_view, wlines, procs_data,
                                hidden=not vis,
                            )
                            c.bar.last_rows = rows
                            frame = paint(rows, cols, foc)
                            c.last_me_key = me_key
                            if frame != c.last_frame:
                                payload = ("\x1b[?2026h" + frame + "\x1b[?2026l").encode()
                                c.last_frame = frame
                                if not c.queue(payload):
                                    drop_client(c.fd)
                                    continue
                    last_shared_sig = shared_sig
                except Exception:
                    note_error()
                next_poll = time.monotonic() + (1.0 if any_visible else 5.0)

            start_waiter()
            has_esc = any(c.bar and c.bar.pending.endswith(b"\x1b") for c in clients.values())
            timeout = 0.05 if has_esc else max(0.02, next_poll - time.monotonic())
            rlist = [server, wake_r]
            if waiter is not None and waiter.stdout is not None:
                rlist.append(waiter.stdout)
            wlist = []
            for fd, c in list(clients.items()):
                rlist.append(fd)
                if c.outbuf or c.next_frame is not None:
                    wlist.append(fd)
            try:
                rready, wready, _ = select.select(rlist, wlist, [], timeout)
            except (InterruptedError, ValueError, OSError):
                continue

            if server in rready:
                while True:
                    try:
                        conn, _ = server.accept()
                    except BlockingIOError:
                        break
                    except OSError:
                        break
                    conn.setblocking(False)
                    hc = HubClient(conn)
                    clients[hc.fd] = hc

            if wake_r in rready:
                try:
                    os.read(wake_r, 512)
                except OSError:
                    pass
                poll_now = True

            if waiter is not None and waiter.stdout in rready:
                try:
                    waiter.stdout.read()
                    waiter.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                waiter = None
                poll_now = True

            for fd in wready:
                c = clients.get(fd)
                if c and not c.flush():
                    drop_client(fd)

            for fd in rready:
                if fd not in clients:
                    continue
                c = clients[fd]
                try:
                    chunk = c.sock.recv(8192)
                except BlockingIOError:
                    continue
                except OSError:
                    drop_client(fd)
                    continue
                if not chunk:
                    drop_client(fd)
                    continue
                c.inbuf.extend(chunk)
                if not process_client_buf(c):
                    drop_client(fd)
    finally:
        remotes.cleanup()
        widget.cleanup()
        if waiter and waiter.poll() is None:
            try:
                waiter.kill()
                waiter.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
        for fd in list(clients):
            drop_client(fd)
        server.close()
        try:
            sock_path.unlink(missing_ok=True)
        except OSError:
            pass
        for fd in (wake_r, wake_w):
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_UN)
            lock_fh.close()
        except OSError:
            pass


def _pane_client_py(pane):
    """Pure-Python fallback thin pane client when no C compiler is available."""
    out = sys.stdout.buffer
    out.write(b"\x1b]2;vtabs\x1b\\\x1b[?25l\x1b[?7l\x1b[?1000h\x1b[?1006h\x1b[?1004h\x1b[r\x1b[2J")
    out.flush()
    try:
        attrs = termios.tcgetattr(0)
        attrs[3] &= ~(termios.ECHO | termios.ICANON | termios.ISIG)
        termios.tcsetattr(0, termios.TCSANOW, attrs)
    except termios.error:
        pass
    os.set_blocking(0, False)
    wake_r, wake_w = os.pipe()
    for fd in (wake_r, wake_w):
        fcntl.fcntl(fd, fcntl.F_SETFL, os.O_NONBLOCK)
    signal.signal(signal.SIGWINCH, lambda *_: None)
    signal.set_wakeup_fd(wake_w)

    def killed(sig, _frame):
        note_exit(pane, f"signal {signal.Signals(sig).name}")
        raise SystemExit(128 + sig)

    signal.signal(signal.SIGHUP, killed)
    signal.signal(signal.SIGTERM, killed)

    def get_size():
        try:
            rows, cols, _, _ = struct.unpack("HHHH", fcntl.ioctl(0, termios.TIOCGWINSZ, b"\x00" * 8))
            if cols > 0 and rows > 0:
                return cols, rows
        except OSError:
            pass
        return 32, 24

    def write_stdout(data):
        view = memoryview(data)
        while view:
            try:
                n = os.write(1, view)
                view = view[n:]
            except BlockingIOError:
                select.select([], [1], [], 0.2)

    sock_path = str(hub_socket_path())
    s = None
    retry = 0.025
    connect_tries = 0
    last_spawn = -10.0
    try:
        while True:
            if s is None:
                if not _owned_socket(sock_path):
                    cand = None
                else:
                    cand = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    if cand is None:
                        raise OSError("hub socket missing or not owned")
                    cand.connect(sock_path)
                    cand.setblocking(False)
                    cols, rows = get_size()
                    cand.sendall(f"P {pane} {cols} {rows}\n".encode())
                    s = cand
                    retry = 0.025
                    connect_tries = 0
                except OSError:
                    if cand is not None:
                        cand.close()
                    connect_tries += 1
                    now = time.monotonic()
                    if connect_tries >= 4 and now - last_spawn >= 1.0:
                        last_spawn = now
                        ensure_hub()
                    rready = select.select([0, wake_r], [], [], retry)[0]
                    retry = min(max(retry * 2, 0.05), 0.25)
                    if 0 in rready:
                        try:
                            if not os.read(0, 4096):
                                return
                        except BlockingIOError:
                            pass
                    if wake_r in rready:
                        try:
                            os.read(wake_r, 512)
                        except OSError:
                            pass
                    continue
            rready = select.select([0, wake_r, s], [], [], 2.0)[0]
            if s in rready:
                try:
                    chunk = s.recv(16384)
                except BlockingIOError:
                    chunk = None
                except OSError:
                    chunk = b""
                if chunk == b"":
                    s.close()
                    s = None
                    continue
                if chunk:
                    eot = chunk.find(b"\x04")
                    if eot >= 0:
                        if eot > 0:
                            write_stdout(chunk[:eot])
                        return
                    write_stdout(chunk)
            if 0 in rready:
                try:
                    data = os.read(0, 4096)
                except BlockingIOError:
                    data = None
                if data == b"":
                    return
                if data and s is not None:
                    try:
                        s.sendall(f"I {len(data)}\n".encode() + data)
                    except OSError:
                        s.close()
                        s = None
            if wake_r in rready:
                try:
                    os.read(wake_r, 512)
                except OSError:
                    pass
                if s is not None:
                    cols, rows = get_size()
                    try:
                        s.sendall(f"R {cols} {rows}\n".encode())
                    except OSError:
                        s.close()
                        s = None
    finally:
        if s is not None:
            s.close()
        for fd in (wake_r, wake_w):
            try:
                os.close(fd)
            except OSError:
                pass


def render():
    pane = os.environ["TMUX_PANE"]
    shim = pane_shim_path()
    if shim is not None:
        exit_log = str(cache_dir() / "sidebar-exits.log")
        os.execv(
            str(shim),
            [str(shim), os.path.abspath(__file__), SOCKET, str(hub_socket_path()), exit_log, sys.executable],
        )
    _pane_client_py(pane)


# ---------------------------------------------------------------- commands


def _tmux_batch(cmds, chunk=25, max_bytes=4096):
    """Run a list of tmux argv tuples batched with `;`, staying well under
    tmux's MAX_IMSGSIZE (~16 KiB) per client message. If a multi-command batch
    errors (e.g. one pane exited mid-flight, which aborts the rest of a tmux
    command sequence), replay that chunk one command at a time so survivors
    still run."""
    def flush(batch):
        if not batch:
            return
        args = []
        for cmd in batch:
            if args:
                args.append(";")
            args.extend(cmd)
        res = tmux(*args)
        if res.returncode != 0 and len(batch) > 1:
            for cmd in batch:
                tmux(*cmd)

    batch, n_bytes = [], 0
    for cmd in cmds:
        cmd_bytes = sum(len(a) + 1 for a in cmd) + 2
        if batch and (len(batch) >= chunk or n_bytes + cmd_bytes > max_bytes):
            flush(batch)
            batch, n_bytes = [], 0
        batch.append(cmd)
        n_bytes += cmd_bytes
    flush(batch)


def refresh():
    """Wake the sidebar hub (or legacy per-window waiters)."""
    if wake_hub():
        return
    ids = {p["window_id"] for p in snapshot() if p["sidebar"]}
    args = []
    for wid in sorted(ids):
        args += ["wait-for", "-S", f"vtabs-{wid}", ";"]
    if args:
        tmux(*args[:-1])


def sidebar_command():
    """The shell command a sidebar pane runs."""
    script = os.path.abspath(__file__)
    shim = pane_shim_path()
    if shim is not None:
        exit_log = str(cache_dir() / "sidebar-exits.log")
        return "exec " + " ".join(
            shlex.quote(a)
            for a in (str(shim), script, SOCKET, str(hub_socket_path()), exit_log, sys.executable)
        )
    return f"exec python3 {shlex.quote(script)} {shlex.quote(SOCKET)} render"


def ensure(target=None):
    if not enabled():
        return
    need = [
        wid
        for wid, wpanes in windows(snapshot()).items()
        if (not target or wid == target) and not any(p["sidebar"] for p in wpanes)
    ]
    if not need:
        refresh()
        return
    cmd = sidebar_command()
    split = f"split-window -fhbd -l {width()} -t "
    to_split = [
        ("if-shell", "-F", "-t", wid, HAS_SIDEBAR, "", split + f"{wid} {tmux_quote(cmd)}")
        for wid in need
    ]
    ensure_hub()
    _tmux_batch(to_split)
    refresh()


def saved_sidebars():
    """(session, window index, pane index) of the sidebars in tmux-resurrect's last save."""
    rdir = os.path.expandvars(option("@resurrect-dir") or "~/.tmux/resurrect")
    try:
        text = Path(os.path.expanduser(rdir), "last").read_text(errors="replace")
    except OSError:
        return set()
    rows = (line.split("\t") for line in text.splitlines() if line.startswith("pane\t"))
    return {
        (r[1], r[2], r[5]) for r in rows
        # The title counts only for the Python fallback: any program can set it.
        if len(r) > 9 and (r[9].startswith("vtabs-pane") or r[6] == "vtabs" and r[9].lower().startswith("python"))
    }


def restored():
    """After a tmux-resurrect restore: sidebars come back as idle shells showing
    old text (resurrect records a pane's child process, and a sidebar has none).
    Start real ones in the same panes, so that no pane index moves, and show
    sidebars again if the save had any."""
    saved = saved_sidebars()
    if not saved:
        tmux("set-option", "-gu", "@vtabs-suspended")  # else ensure() does nothing
        ensure()
        return
    fmt = SEP.join("#{%s}" % f for f in (
        "session_name", "window_index", "pane_index", "pane_id", "pane_current_command",
        "@vtabs", "pane_title", "pane_start_command"))
    rows = [line.split(SEP) for line in tmux("list-panes", "-a", "-F", fmt).stdout.splitlines()]
    # A shell resurrect made: it replays the pane's saved text, or got its title.
    dead = [
        r[3] for r in rows
        if tuple(r[:3]) in saved and r[4] in SHELLS and not r[5]
        and (r[6] == "vtabs" or "pane_contents" in r[7])
    ]
    # Suspended: no hook may split in a second sidebar meanwhile, while the hub
    # already counts sidebars as shown.
    tmux("set-option", "-g", "@vtabs-suspended", "1", ";", "set-option", "-g", "@vtabs-enabled", "on")
    try:
        ensure_hub()
        cmd = sidebar_command()
        for pid in dead:
            tmux("respawn-pane", "-k", "-t", pid, cmd)
        time.sleep(1)  # the new sidebars mark their panes (@vtabs)
    finally:
        tmux("set-option", "-gu", "@vtabs-suspended")
    ensure()
    fit()


def tmux_quote(text):
    """Quote for tmux's command parser (double quotes expand $ and ~)."""
    for char in '\\"$':
        text = text.replace(char, "\\" + char)
    return f'"{text}"'


def toggle():
    if option("@vtabs-enabled") == "on":
        tmux("set-option", "-g", "@vtabs-enabled", "off")
        pids = dict.fromkeys(p["pane_id"] for p in snapshot() if p["sidebar"])
        _tmux_batch([("kill-pane", "-t", pid) for pid in pids])
        wake_hub()
    else:
        tmux("set-option", "-g", "@vtabs-enabled", "on")
        ensure()


def focus():
    """Show sidebars if hidden, then focus the current window's sidebar."""
    if option("@vtabs-enabled") != "on":
        tmux("set-option", "-g", "@vtabs-enabled", "on")
        ensure()
    tmux("select-pane", "-t", "{top-left}")


def tidy():
    kills = [
        ("kill-window", "-t", wpanes[0]["window_id"])
        for wpanes in windows(snapshot()).values()
        if not any(not p["sidebar"] for p in wpanes)
    ]
    _tmux_batch(kills)
    refresh()


def fit():
    w = str(width())
    pids = dict.fromkeys(
        pane["pane_id"] for pane in snapshot() if pane["sidebar"] and pane["pane_width"] != w
    )
    _tmux_batch([("resize-pane", "-t", pid, "-x", w) for pid in pids])


def latest_window(panes):
    """The "$s:@w" target whose unseen blocked/error/done state is newest."""
    best, best_since = None, -1
    for wid, wpanes in windows(panes, per_session=True).items():
        for p in wpanes:
            since = p.get("@agent-state-since", "")
            if unseen(p) and since.isdigit():
                # A window linked into several sessions: prefer an attached one.
                rank = (int(since), p["session_attached"] != "0")
                if best is None or rank > best_since:
                    best, best_since = wid, rank
    return best


def unseen(pane):
    """An attention state (done/blocked/error, or a question, also from a turn
    still waiting on its background work) not yet shown. Only done dims when
    seen (state_of); a seen blocked/error/question stays bright but is skipped
    by `latest`, so repeated prefix+g walks on to older ones."""
    since = pane["@agent-state-since"]
    return (
        not pane["sidebar"]
        and (effective(pane) in ATTENTION or state_of(pane) == "asks")
        and since and pane["@agent-seen"] != since
    )  # fmt: skip


# An agent's state outlives it when it has no session-end hook (agy) or
# crashed: once its pane is back at a shell, the state is dropped. A pane at a
# shell may also hold the agent suspended (Ctrl-Z), so it must have stayed at
# the shell this long, and a process scan taken since (PROC_EVERY) must show
# no stopped job in it.
STALE_AFTER = 15
SHELL_FORMAT = "#{m/r:^(" + "|".join(sorted(SHELLS)) + ")$,#{pane_current_command}}"
# Not @cc-*: the widget already ignores them without @agent-state, and
# statusline.py's export cache assumes only SessionEnd unsets them.
AGENT_OPTIONS = ("@agent-state", "@agent-state-since", "@agent-seen", "@agent-harness", "@agent-ask", "@agent-topic")


def clear_stale(panes, now, at_shell, procs, procs_at):
    """Drop agent state from local panes whose foreground is a shell again.

    at_shell: {pane_id: first seen at a shell}, kept by the caller across
    calls; procs/procs_at: the latest pane_procs() scan and when it ran."""
    args = []
    for p in panes:
        if p["sidebar"] or p["pane_current_command"] not in SHELLS:
            at_shell.pop(p["pane_id"], None)
            continue
        since = at_shell.setdefault(p["pane_id"], now)
        if not p["@agent-state"] or now - since < STALE_AFTER or procs_at <= since:
            continue
        if procs.get(p["pane_id"], {}).get("stopped"):
            continue  # suspended agent (or another job): keep its state
        if unseen(p):
            continue  # e.g. `agy -p` finished in a hidden window: keep the bright + until seen
        # Decided from a snapshot that may be seconds old: tmux re-checks at
        # write time that the state is unchanged (a new session's hook may
        # have just set it) and the pane is still at a shell.
        pane_id = p["pane_id"]
        unset = " ; ".join(f"set-option -pu -t {pane_id} {name}" for name in AGENT_OPTIONS)
        same = f"#{{==:#{{@agent-state-since}},{p['@agent-state-since']}}}"
        args += ["if-shell", "-F", "-t", pane_id, f"#{{&&:{same},{SHELL_FORMAT}}}", unset, ";"]
    for gone in set(at_shell) - {p["pane_id"] for p in panes}:
        del at_shell[gone]
    if args:
        tmux(*args, "refresh-client", "-S")


def mark_seen(panes, windows_shown=None):
    """Mark attention states seen in windows shown on a focused client (or in
    `windows_shown`): a "+" dims, and `latest` skips them. Asks tmux for
    clients only when something is unseen."""
    todo = [p for p in panes if unseen(p)]
    if not todo:
        return
    if windows_shown is None:
        # Only a window currently active in an attached session can be shown on
        # a focused client: skip list-clients when all unseen turns are hidden.
        todo = [p for p in todo if p["window_active"] == "1" and p["session_attached"] != "0"]
        if not todo:
            return
        out = tmux("list-clients", "-F", "#{client_flags}" + SEP + "#{window_id}").stdout
        windows_shown = {
            wid for flags, _, wid in (line.partition(SEP) for line in out.splitlines())
            if "focused" in flags.split(",")
        }  # fmt: skip
    args = []
    for p in todo:
        if p["window_id"] in windows_shown:
            args += ["set-option", "-p", "-t", p["pane_id"], "@agent-seen", p["@agent-state-since"], ";"]
    if args:
        tmux(*args, "refresh-client", "-S")


def seen():
    mark_seen(snapshot())


def jump_latest(panes, current=None):
    """Pick the latest unseen window and mark it seen (the jump counts as
    seeing it, focus reports or not), so the next press moves on to the next
    newest. If that is the `current` window, it is marked and skipped."""
    target = latest_window(panes)
    if target and target == current:
        wid = target.split(":", 1)[1]
        mark_seen(panes, {wid})
        panes = [
            dict(p, **{"@agent-seen": p["@agent-state-since"]})
            if p["window_id"] == wid and unseen(p) else p
            for p in panes
        ]  # fmt: skip
        target = latest_window(panes)
    if target:
        mark_seen(panes, {target.split(":", 1)[1]})
    return target


def expire(pane, since):
    """Timer end for a "waiting" report (scheduled by both state writers):
    turn it into done if it is still the same waiting turn, and mark it seen
    if it is being watched, like a direct finish. A raised limit re-arms."""
    if not re.fullmatch(r"%\d+", pane) or not since.isdigit():
        return
    left = int(since) + waiting_max(fresh=True) - time.time()
    if left > 1:
        script = shlex.quote(os.path.abspath(__file__))
        tmux("run-shell", "-b", f"sleep {int(left) + 1} && python3 {script} {shlex.quote(SOCKET)} expire {pane} {since}")
        return
    same = f"#{{&&:#{{==:#{{@agent-state}},waiting}},#{{==:#{{@agent-state-since}},{since}}}}}"
    tmux("if-shell", "-F", "-t", pane, same, f"set-option -p -t {pane} @agent-state done")
    seen()
    tmux("refresh-client", "-S")


def latest():
    """Show the window that most recently finished or started waiting."""
    current = tmux("display", "-p", "#{session_id}:#{window_id}").stdout.strip()
    target = jump_latest(snapshot(), current or None)
    if target:
        tmux("switch-client", "-t", target)
    else:
        tmux("display-message", "vtabs: nothing waiting")


REF_QUERY = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com/([\w.-]+)/([\w.-]+)/(?:pull|issues)/(\d+)\S*"
    r"|(?:([\w.-]+)/)?([\w.-]+)#(\d+)"
)


def parse_ref(text):
    """(owner or "", repo, number) of a PR/issue URL, owner/repo#N or repo#N."""
    m = REF_QUERY.fullmatch(text.strip())
    if not m:
        return None
    if m.group(1):
        return m.group(1).lower(), m.group(2).lower(), m.group(3)
    return (m.group(4) or "").lower(), m.group(5).lower(), m.group(6)


def ref_matches(query, ref):
    owner, repo, number = query
    r_owner, _, rest = ref.lower().partition("/")
    r_repo, _, r_number = rest.partition("#")
    return r_repo == repo and r_number == number and (not owner or owner == r_owner)


def find_matches(query, panes, remotes):
    """Panes whose session touched `query`, best first: acted on before
    viewed, then most recently. Each is (acted, epoch, pane, target), target a
    local "$s:@w" or a remote_target(); remote panes count only in the
    session their ssh window shows (one we can select)."""
    found = []
    for p in panes:
        if not p["sidebar"]:
            for ref, acted, when in pane_refs(p):
                if ref_matches(query, ref):
                    found.append((acted, when, p, key(p)))
    for local, info in (remotes or {}).items():
        if info.get("lost") or not info.get("panes"):
            continue
        for p in info["panes"]:
            if p["sidebar"] or p["session_name"] != info["session"]:
                continue
            for ref, acted, when in pane_refs(p):
                if ref_matches(query, ref):
                    found.append((acted, when, p, remote_target(info["host"], p, local)))
    found.sort(key=lambda m: (m[0], m[1]), reverse=True)
    return found


def live_panes():
    """snapshot() with wrapper-started agents found by our own ps scan, not the
    sidebars' (fresh only while one is visible, and up to AGENTS_FRESH old):
    they are found with sidebars hidden or off, and one that just exited is not."""
    panes = snapshot(overlay=False)
    try:
        ps_text = subprocess.run(AGENTS_PS, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        ps_text = ""  # tmux's own view still finds ordinary agent panes
    owners = {}
    pane_map = {p["pane_pid"]: p["pane_id"] for p in panes if p.get("pane_pid")}
    apply_agents(panes, pane_agents(ps_text, pane_map, owners))
    for p in panes:
        name, pid = owners.get(p["pane_id"], (None, None))
        p["agent_pid"] = pid if name == harness(p) else None
    return panes


def jump_to(target, pane_id, remotes):
    """Switch the tmux client to a local "$s:@w" target and pane, or to a
    remote_target(): the remote pane, and locally the ssh pane showing it.
    Returns tmux's CompletedProcess."""
    if target.startswith("remote|"):
        host, session, _, local = parse_remote_target(target)
        info = remotes.get(local)
        # The ssh window may have disconnected or moved on since the target
        # was listed (Raycast keeps its list): select only what it still shows.
        if not info or info.get("lost") or not info.get("conn"):
            return subprocess.CompletedProcess([], 1, "", "remote window is gone")
        if (info.get("host"), info.get("session")) != (host, session):
            return subprocess.CompletedProcess([], 1, "", f"that window now shows {info.get('host')}, not {host}:{session}")
        remote_select(target, info["conn"], pane_id)
        ssh_pane = info.get("pane")
        return tmux("switch-client", "-t", local, *([";", "select-pane", "-t", ssh_pane] if ssh_pane else []))
    return tmux("switch-client", "-t", target, ";", "select-pane", "-t", pane_id)


def find(text="", *flags):
    """Go to the pane whose agent session touched a PR/issue (vtabs-find.sh,
    Raycast). Prints what it found; exits 1 if nothing matched."""
    query = parse_ref(text)
    if not query:
        print(f"not a GitHub PR/issue: {text.strip()[:80]}")
        raise SystemExit(2)
    now = int(time.time())
    remotes = Shared.read(now) or {}
    matches = find_matches(query, live_panes(), remotes)
    name = f"{query[1]}#{query[2]}"
    if not matches:
        print(f"no agent session has touched {name}")
        raise SystemExit(1)
    if "--list" not in flags:
        acted, when, p, target = matches[0]
        done = jump_to(target, p["pane_id"], remotes)
        if done.returncode:  # no client to switch, or the pane is gone
            print(f"found {name} but could not switch: {done.stderr.strip() or 'tmux failed'}")
            raise SystemExit(3)
    for acted, when, p, target in matches:
        where = f"{p['remote']}:" if p.get("remote") else ""
        ago = age(str(when), now)
        print(f"{where}{p['session_name']}:{p['window_index']} {pane_label(p)} "
              f"({'acted' if acted else 'viewed'} {'just now' if ago == 'now' else ago + ' ago'})")


# ------------------------------------------------ agent session search
#
# One lookup for every front end: the Raycast "Search Agent Sessions" list
# (it filters session_entries() itself), the tmux picker (sessions --pick)
# and one-shot callers such as vtabs-find.sh or voice (sessions --query Q --jump).


def session_entries(panes, remotes, now, windows_too=False):
    """Every agent session we can jump to, as plain dicts: local agent panes,
    and remote ones in the session their ssh window shows (one we can select).
    Most recently changed first. `windows_too`: also every other local tmux
    window, by its active pane ("kind": "window"), after the agents."""
    out = []
    agent_windows = set()

    def add(p, target, host):
        # A running harness only: @agent-state outlives an agent that exited
        # without SessionEnd (agy, a crash), and the pane is a shell again.
        name = session_harness(p, host)
        if p["sidebar"] or not name:
            return
        if not host:
            agent_windows.add(p["window_id"])
        path = p.get("pane_current_path", "")
        refs = [{"ref": ref, "acted": acted, "when": when} for ref, acted, when in pane_refs(p)]
        since = p.get("@agent-state-since", "")
        keywords = [os.path.basename(path), p["session_name"], p.get("window_name", ""), name or "", host]
        title = pane_label(p)
        if p.get("@agent-topic") and title != (original := native_label(p)):
            keywords.append(original)
        for r in refs:
            keywords += [r["ref"], r["ref"].split("/", 1)[-1], "#" + r["ref"].rsplit("#", 1)[-1]]
        out.append({
            "kind": "agent",
            "target": target,
            "pane": p["pane_id"],
            "host": host,
            "where": f"{host + ':' if host else ''}{p['session_name']}:{p['window_index']}",
            "title": title,
            "harness": name or "",
            "state": state_of(p) or "",
            "since": int(since) if since.isdigit() else 0,
            "age": age(since, now),
            "path": path,
            "repo": os.path.basename(path.rstrip("/")),
            "session_id": p.get("@agent-session", ""),
            "refs": refs,
            "keywords": [k for k in dict.fromkeys(keywords) if k],
        })  # fmt: skip

    # One entry per pane: a linked window lists its panes once per session
    # (the one being viewed wins, as in own_record()), and two ssh windows can
    # show the same remote session (the first wins). A duplicate would tie
    # with itself and stop --jump.
    best = {}
    for p in panes:
        rank = (p["session_attached"] != "0", p["window_active"] == "1")
        if p["pane_id"] not in best or rank > best[p["pane_id"]][0]:
            best[p["pane_id"]] = (rank, p)
    for _, p in best.values():
        add(p, key(p), "")
    shown = set()
    for local, info in (remotes or {}).items():
        if info.get("lost") or not info.get("panes"):
            continue
        for p in info["panes"]:
            ident = (info["host"], p["pane_id"], p.get("pane_pid", ""))
            if p["session_name"] == info["session"] and ident not in shown:
                shown.add(ident)
                add(p, remote_target(info["host"], p, local), info["host"])
    out.sort(key=lambda e: e["since"], reverse=True)
    if windows_too:
        # A window's active pane, or its first real one while its sidebar has focus.
        # (A linked window once, by the session being viewed.)
        reps = {}
        for p in panes:
            if not p["sidebar"] and p["window_id"] not in agent_windows:
                rank = (p["pane_active"] == "1", p["session_attached"] != "0", p["window_active"] == "1")
                if p["window_id"] not in reps or rank > reps[p["window_id"]][0]:
                    reps[p["window_id"]] = (rank, p)
        for _, p in reps.values():
            path = p.get("pane_current_path", "")
            out.append({
                "kind": "window", "target": key(p), "pane": p["pane_id"], "host": "",
                "where": f"{p['session_name']}:{p['window_index']}", "title": pane_label(p),
                "harness": "", "state": "", "since": 0, "age": "", "path": path,
                "repo": os.path.basename(path.rstrip("/")), "session_id": "", "refs": [],
                "keywords": [k for k in dict.fromkeys(
                    [p["pane_current_command"], p["session_name"], p.get("window_name", "")]) if k],
            })  # fmt: skip
    return out


# A query word scores by the best field it appears in: the title says what a
# session is about, refs and the repo where, the rest only narrows.
SEARCH_FIELDS = (("title", 4), ("refs", 3), ("repo", 2), ("path", 1), ("other", 1))


def search_score(entry, query):
    """How well `entry` matches `query` (0: not at all). A PR/issue query
    matches sessions that touched it; otherwise every word must appear."""
    ref = parse_ref(query)
    if ref:
        hits = [r for r in entry["refs"] if ref_matches(ref, r["ref"])]
        return max((3 if r["acted"] else 2) for r in hits) * 4 if hits else 0
    fields = {
        "title": entry["title"],
        "refs": " ".join(r["ref"] for r in entry["refs"]),
        "repo": entry["repo"],
        "path": entry["path"],
        "other": " ".join([entry["where"], entry["harness"], entry["state"]] + entry["keywords"]),
    }
    fields = {k: v.lower() for k, v in fields.items()}
    total = 0
    for word in query.lower().split():
        # A word start counts double: "ci" is about "CI load", not "efficiency".
        start = re.compile(r"(?<![a-z0-9])" + re.escape(word))
        best = max(
            (w * (2 if start.search(fields[name]) else 1) for name, w in SEARCH_FIELDS if word in fields[name]),
            default=0,
        )
        if not best:
            return 0
        total += best
    return total


def search(entries, query):
    """Entries matching `query`, best first (then most recent)."""
    scored = [(search_score(e, query), e) for e in entries] if query.strip() else [(1, e) for e in entries]
    scored = [(s, e) for s, e in scored if s]
    scored.sort(key=lambda m: (m[0], m[1]["kind"] == "agent", m[1]["since"]), reverse=True)
    return [dict(e, score=s) for s, e in scored]


def clear_winner(matches):
    """The one match a one-shot caller may jump to without asking."""
    if len(matches) == 1 or (len(matches) > 1 and matches[0]["score"] > matches[1]["score"]):
        return matches[0]
    return None


def session_line(e):
    if e["kind"] == "window":
        return f"{e['where']}  {e['title']}  [{e['keywords'][0] if e['keywords'] else 'window'}]"
    state = f" {e['state']}" + (f" {e['age']}" if e["age"] else "") if e["state"] else ""
    refs = " ".join(r["ref"].split("/", 1)[-1] for r in e["refs"] if r["acted"])[:60]
    return f"{e['where']}  {e['title']}  [{e['harness'] or '?'}{state}]" + (f"  {refs}" if refs else "")


def sessions(*args):
    """List agent sessions; see the section comment. Flags:
    --json           machine-readable entries (with "score" when querying)
    --all            other tmux windows too, after the agent sessions
    --query TEXT     only sessions matching TEXT (words or a PR/issue)
    --jump           go to the clear best match; exit 4 when several tie
    --pick           choose with fzf (the tmux popup), then go there
    Exit 1 when nothing matches, 3 when tmux could not switch."""
    args = list(args)
    query = ""
    if "--query" in args:
        i = args.index("--query")
        query = " ".join(args[i + 1 : i + 2])
    now = int(time.time())
    remotes = Shared.read(now) or {}
    matches = search(session_entries(live_panes(), remotes, now, "--all" in args), query)
    if "--pick" in args:
        return pick_session_fzf(matches, query, remotes)
    if "--json" in args and "--jump" not in args:
        print(json.dumps(matches))
        return
    if not matches:
        print(f"no agent session matches {query!r}" if query else "no agent sessions")
        raise SystemExit(1)
    if "--jump" in args:
        best = clear_winner(matches)
        if best is None:
            print(f"{len(matches)} sessions match: " + " · ".join(e["title"] for e in matches[:4]))
            raise SystemExit(4)
        done = jump_to(best["target"], best["pane"], remotes)
        if done.returncode:
            print(f"found {best['title']} but could not switch: {done.stderr.strip() or 'tmux failed'}")
            raise SystemExit(3)
        print(session_line(best))
        return
    for e in matches:
        print(session_line(e))


def jump(target="", pane_id="", *_):
    """Go to a session_entries() target and pane (Raycast's Enter)."""
    if not target or not pane_id:
        raise SystemExit("usage: jump TARGET PANE")
    done = jump_to(target, pane_id, Shared.read(int(time.time())) or {})
    if done.returncode:
        print(done.stderr.strip() or "tmux failed")
        raise SystemExit(3)


def pick_session_fzf(matches, query, remotes):
    """fzf over the sessions (tmux popup: vtabs.conf), then jump."""
    if not matches:
        print("no agent sessions")
        raise SystemExit(1)
    # Shown dim after each line, so fzf also matches what the line leaves out:
    # repo, directory, every ref, window and host names (as --query does).
    def extra(e):
        words = [e["repo"], e["path"]] + [r["ref"] for r in e["refs"]] + e["keywords"]
        return " ".join(dict.fromkeys(w for w in words if w))

    lines = [f"{i}\t{session_line(e)}\t\x1b[2m{extra(e)}\x1b[0m" for i, e in enumerate(matches)]
    try:
        chosen = subprocess.run(
            ["fzf", "--ansi", "--delimiter", "\t", "--with-nth", "2..", "--no-sort", "--query", query,
             "--prompt", "agent session> ", "--height", "100%", "--reverse", "--no-preview"],
            input="\n".join(lines), stdout=subprocess.PIPE, text=True,
        ).stdout.strip()  # fmt: skip
    except OSError:
        print("fzf not found")
        raise SystemExit(1)
    if not chosen:
        return
    e = matches[int(chosen.split("\t", 1)[0])]
    done = jump_to(e["target"], e["pane"], remotes)
    if done.returncode:
        print(done.stderr.strip() or "tmux failed")
        raise SystemExit(3)


def adopt(target=None, mouse_x=None):
    """After a mouse drag of a sidebar edge: its width becomes every sidebar's.

    MouseDragEnd1Border fires for any border in the window, so with mouse_x
    the drag must have ended on the sidebar's own right edge."""
    for pane in snapshot():
        if pane["sidebar"] and (target is None or pane["window_id"] == target):
            if mouse_x is not None and mouse_x.isdigit():
                right = tmux("display", "-p", "-t", pane["pane_id"], "#{pane_right}").stdout
                if not right.strip().isdigit() or abs(int(mouse_x) - int(right) - 1) > 1:
                    return  # another border
            cols = int(pane["pane_width"])
            if cols >= MIN_WIDTH and cols != width():
                save_width(cols)
                fit()
            return


def main(argv):
    global SOCKET
    if len(argv) < 3:
        raise SystemExit(__doc__)
    SOCKET, command, args = argv[1], argv[2], argv[3:]
    if SOCKET == "-":  # e.g. typed into a shell by tmux-resurrect
        SOCKET = os.environ.get("TMUX", "").split(",", 1)[0]
    commands = {
        "toggle": toggle,
        "focus": focus,
        "ensure": ensure,
        "restored": restored,
        "refresh": refresh,
        "tidy": tidy,
        "fit": fit,
        "latest": latest,
        "expire": expire,
        "seen": seen,
        "adopt": adopt,
        "find": find,
        "sessions": sessions,
        "topic": topic,
        "jump": jump,
        "render": render,
        "hub": hub,
        "procs": procs,
    }
    if command not in commands:
        raise SystemExit(__doc__)
    if command in ("render", "procs", "hub", "find", "sessions", "topic", "jump"):  # sidebar, hub, scan, and find's output
        commands[command](*args)
        return
    # Everything else runs from hooks and key bindings (run-shell -b): tmux
    # shows a non-zero exit over the active pane ("... tidy returned 1"), e.g.
    # a 5 s timeout on a busy server. Log it and exit 0 instead.
    try:
        commands[command](*args)
    except (Exception, SystemExit) as e:
        if isinstance(e, SystemExit) and not e.code:
            return
        note_error()


if __name__ == "__main__":
    main(sys.argv)
