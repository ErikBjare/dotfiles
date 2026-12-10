#!/usr/bin/env python3
"""Vertical tabs for tmux: a sidebar listing sessions and windows (Herdr-lite).

Each window gets its own narrow sidebar pane on the left, so pane widths stay
stable when switching windows (a single pane that follows you around would
resize every TUI on each switch). Window labels use the pane title (e.g. a
Claude Code session name) on one line, cut with … before a "+N" pane count,
with the OSC 7501 agent state rolled up per window (see agent-status.py). A
window running ssh is labelled "⇄ host · session" in its own colour; once ssh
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
resume by itself, so it does not count as wanting you. prefix+g (vtabs.py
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
remote and shows the local window.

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
vtabs-find.sh wraps it for Raycast (the front Chrome tab's PR by default).

Bottom widget: the output of @vtabs-widget (a command; default vtabs-widget.py
next to this file, "none" disables) fills otherwise empty rows. It gets the
sidebar's state as JSON on stdin and prints lines (SGR colours allowed), like
Claude Code's statusline. Only the visible sidebar runs it, in the background,
when the state changed or @vtabs-widget-interval seconds (default 30) passed.

No daemon: the server-wide @vtabs-enabled option is the only state besides
that width and the caches. A sidebar wakes on its window's wait-for channel ("vtabs-@N",
signalled by hooks), polls once a second while visible, and sleeps otherwise.

    vtabs.py SOCKET toggle            show/hide sidebars in every window
    vtabs.py SOCKET focus             show sidebars if hidden, focus this one
    vtabs.py SOCKET ensure [@WINDOW]  add sidebars where missing, if enabled
    vtabs.py SOCKET refresh           wake every sidebar (windows added/closed)
    vtabs.py SOCKET tidy              close windows left with only a sidebar
    vtabs.py SOCKET fit               restore sidebar width after a resize
    vtabs.py SOCKET latest            go to the latest blocked/error/unseen window
    vtabs.py SOCKET expire %PANE SINCE  waiting -> done if still that turn (timer)
    vtabs.py SOCKET seen              mark finished turns on focused clients seen
    vtabs.py SOCKET adopt [@WINDOW]   take that sidebar's width for all (drag end)
    vtabs.py SOCKET find REF [--list] go to the agent pane that touched a PR/issue
    vtabs.py SOCKET render            the sidebar program (runs in the pane)

SOCKET is the tmux socket path, or - to take it from $TMUX.
"""

import fcntl
import fnmatch
import hashlib
import json
import os
import re
import select
import shlex
import signal
import socket
import subprocess
import sys
import termios
import time
import traceback
import unicodedata
from pathlib import Path

SOCKET = ""
SHELLS = {"sh", "bash", "zsh", "fish", "dash", "ksh", "tcsh", "nu", "xonsh"}
# Priority order and glyphs match the status-bar badge in agent-status.conf.
BADGES = {
    "blocked": ("!", 221),
    "error": ("x", 196),
    "working": ("~", 229),
    "waiting": ("…", 110),  # turn over, own background work still running
    "done": ("+", 123),
    "seen": ("+", 242),  # done, and since shown on a focused client
    "idle": (".", 245),
}
# States that want the user, for `latest` (seen is a finish already looked at).
ATTENTION = {"blocked", "error", "done"}
PRIORITY = {state: i for i, state in enumerate(BADGES)}
FIELDS = (
    "session_id session_name session_attached window_id window_index window_name "
    "window_active window_bell_flag pane_id pane_pid pane_active "
    "pane_width pane_height pane_current_command pane_current_path "
    "pane_title pane_start_command @agent-state @agent-state-since "
    "@agent-seen @vtabs @cc-ctx @cc-cost @cc-cache-exp @cc-model "
    "history_size history_bytes cursor_x cursor_y @vtabs-ssh @vtabs-ssh-lost @agent-refs"
).split()
# Local panes only: remote polls (and their caches) keep FIELDS' layout.
LOCAL_FIELDS = FIELDS + ["@agent-harness"]
# Any sidebar in the window, or zoomed (splitting would unzoom it).
# The exact command ensure() starts a sidebar with; tmux 3.5 reports it
# double-quoted. Anything looser would match e.g. "nvim vtabs.py", and
# sidebars get killed on toggle off.
START = "exec python3 *vtabs.py * render"
HAS_SIDEBAR = (
    "#{||:#{window_zoomed_flag},#{P:#{?#{||:#{@vtabs},#{||:"
    f'#{{m:{START},#{{pane_start_command}}}},#{{m:"{START}",#{{pane_start_command}}}}'
    "}},1,}}}"
)
SEP = "\t"  # tmux escapes control chars in output, but not tab; titles cannot hold one
HOSTNAMES = {socket.gethostname(), socket.gethostname().split(".")[0]}


def tmux(*args, check=False):
    result = subprocess.run(
        ["tmux", "-S", SOCKET, *args], capture_output=True, text=True, timeout=5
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
    "@cc-7d",
    "@cc-7d-reset",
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


def snapshot():
    """All panes, in tmux order (sessions by name, windows/panes by index)."""
    fmt = SEP.join("#{%s}" % f for f in LOCAL_FIELDS)
    out = tmux("list-panes", "-a", "-F", fmt, check=True).stdout
    panes = []
    for line in out.splitlines():
        values = line.split(SEP)
        if len(values) == len(LOCAL_FIELDS):
            pane = dict(zip(LOCAL_FIELDS, values))
            pane["sidebar"] = is_sidebar(pane)
            panes.append(pane)
    return panes


def is_sidebar(pane):
    # Never the title: any program can set it, and sidebars get killed.
    start = pane["pane_start_command"]
    if len(start) > 1 and start[0] == start[-1] == '"':
        start = start[1:-1]
    return bool(pane["@vtabs"]) or fnmatch.fnmatchcase(start, START)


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


def char_cells(char):
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in "WF" else 1


def cells(text):
    """Terminal columns `text` occupies (CJK and most emoji take two)."""
    return sum(char_cells(c) for c in text)


def clip(text, width, ellipsis=False):
    """Cut `text` to at most `width` columns, ending in … if cut and asked."""
    if cells(text) <= width:
        return text
    room = width - 1 if ellipsis else width
    out, used = "", 0
    for char in text:
        if used + char_cells(char) > room:
            break
        out += char
        used += char_cells(char)
    return out + ("…" if ellipsis and width > 0 else "")


def pad(text, width):
    return text + " " * max(width - cells(text), 0)


# ---------------------------------------------------------------- labels


# A remote tmux's set-titles-string wrapped around the inner title:
# '[sess:win] TITLE (/path)' or 'sess:1:claude - "TITLE"'.
REMOTE_TITLE = (
    re.compile(r'^[^:\s"]+:\d+:\S+ - "(.*)"\s*$'),
    re.compile(r"^\[[^\]]*\]\s+(.*?)(?:\s+\((?:/|~)[^)]*\))?$"),
)


def pane_label(pane):
    cmd = pane["pane_current_command"]
    where = os.path.basename(pane["pane_current_path"].rstrip("/")) or "/"
    if cmd in SHELLS:
        return where  # a shell's title is usually stale (last command)
    title = pane["pane_title"].strip()
    if cmd in ("ssh", "mosh-client", "autossh", "et"):
        title = unmosh(title)
        for pattern in REMOTE_TITLE:
            if m := pattern.match(title):
                title = m.group(1).strip()
                break  # the inner title may itself start with "[tag]"
    # Drop status glyphs Claude Code/gptme/agy prefix to the title ("✳ ", "✦ ", spinners).
    title = re.sub(r"^[^\w@~/(\[]+", "", title).strip()
    if title and title not in HOSTNAMES:
        return title
    return f"{cmd}:{where}"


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

    A Claude Code pane that reports nothing (e.g. on a host without these
    hooks) counts as working while its title shows the braille spinner."""
    state = effective(pane)
    if not state and pane.get("remote") and SPINNER.match(pane["pane_title"]):
        return "working"
    since = pane.get("@agent-state-since", "")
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


# Which agent runs in a pane, and how its window row marks it: Claude Code's
# star in its orange, Antigravity's (agy) in Gemini blue, gptme, Codex.
HARNESSES = {
    "claude": ("✳", 173),
    "agy": ("✦", 75),
    "gptme": ("◆", 114),
    "codex": ("◎", 252),
}


GPTME_PROCESS = re.compile(r"(?i)python[\d.]*|gptme")


def harness(pane):
    """The agent harness in a pane: @agent-harness (set by agent-status.py
    for gptme, which runs as a python process), else its command's name."""
    command = pane["pane_current_command"]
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


def window_info(panes):
    """Label, rolled-up state and extra pane count for one window."""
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
        "label": pane_label(rep),
        "state": rollup(state_of(p) for p in real),
        "since": rep.get("@agent-state-since", "") if state_of(rep) else "",
        "extra": len(real) - 1,
        "harness": harness(rep),
        "ref": shown_ref(rep),
    }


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
    for wid, wpanes in windows(panes, per_session=True).items():
        info = window_info(wpanes)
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
            if wid in remotes and not info["state"]:
                # An ssh window is labelled by where it is connected; while
                # connected it shows the remote session's state, also in its
                # session's header (rolled up below).
                remote = remotes[wid]
                session = f" · {remote['session']}" if remote["session"] else ""
                info.update(label=f"⇄ {remote['host']}{session}")
                if remote.get("lost"):
                    info.update(remote="lost")
                else:
                    info.update(remote="live", **remote_state(remote))
            sessions.setdefault(first["session_id"], (first, []))[1].append(info)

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
            state = rollup(w["state"] for w in wins)
            out.append((badge_right(head, state, cols), sid, False))
            if not folded:
                idx_w = max(len(w["index"]) for w in wins)
                for win in wins:
                    sel = win["id"] == key(me)
                    remote = remotes.get(win["id"])
                    # Inside an ssh window, the remote window shown is the
                    # selection; its local parent gets a softer highlight.
                    inner = sel and remote and remote_active(remote)
                    out.extend(window_rows(win, "parent" if inner else sel, idx_w, cols, now))
                    out.extend(proc_rows(win, idx_w))
                    if win["id"] in remotes:
                        out.extend(remote_rows(remotes[win["id"]], sel, idx_w, cols, now, win["id"]))
        # Remote sessions seen on a host but shown by no ssh window here: one
        # group per host, after the local sessions (not clickable).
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
    out = layout(False)
    if len(out) > budget:
        out = layout(True)
    if len(out) > budget:  # scroll so the selected window stays in view
        selected = next((i for i, row in enumerate(out) if row[2]), 0)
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
    if focused:
        hint = " ↑↓ switch  1-9  g latest  ⏎ back  P procs"
        out.append(([(hint[:cols], "38;5;245")], None, False))
    return out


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


def remote_rows(info, selected, idx_w, cols, now, local=""):
    """Rows nested under a local ssh window: the remote session it shows.
    The host's other sessions are listed once, at the bottom."""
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
        hit = bool(selected) and wid.rsplit(":", 1)[-1] == remote_active(info)
        for segs, _, _ in window_rows(win, hit, idx_w + 2, cols, now):
            if not hit:
                segs[1] = (segs[1][0], "38;5;242")  # dim nested index
            out.append((segs, win["id"], hit))
    return out


def remote_elsewhere(remotes):
    """{label: {session: (windows, state)}} for remote sessions that no local
    ssh window shows, from the hosts' live polls.

    One group per remote tmux server. Polls that share a pane (its pid,
    unique per machine, with pane id and session) are the same server,
    however ssh was invoked (ssh box, ssh me@box, ssh -A box, any alias);
    me@box and you@box running their own servers stay apart. The label is
    the host, or the ssh destination when two servers share a host name.
    """
    def pane_keys(panes):
        return {(p["pane_pid"], p["pane_id"], p["session_name"]) for p in panes if p.get("pane_pid")}

    servers = []  # [host, pane keys, polls]
    for info in remotes.values():
        if info.get("lost") or not info["panes"]:
            continue
        pids = pane_keys(info["panes"])
        group = [info["host"], pids, [info]]
        for other in [s for s in servers if s[1] & pids]:
            servers.remove(other)
            group[0] = other[0]  # named as first seen
            group[1] |= other[1]
            group[2] = other[2] + group[2]
        servers.append(group)
    names = [host for host, _, _ in servers]
    out = {}
    for host, _, polls in servers:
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
    module (node …/.bin/vite → vite, python -m http.server → http.server)."""
    argv = args.split()
    if not argv:
        return "?"
    base = os.path.basename(argv[0])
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


def procs():
    """Scan processes once and publish pane_procs() for every sidebar (run in
    the background by the visible sidebar, every PROC_EVERY seconds)."""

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
    found = pane_procs(
        run("ps", "-ax", "-o", "pid=,ppid=,stat=,args="),
        run("lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "pn"),
        panes,
    )
    path = Procs.path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.part")
    tmp.write_text(json.dumps(found))
    os.replace(tmp, path)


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
        server = hashlib.sha1(SOCKET.encode()).hexdigest()[:8]
        return cache_dir() / f"procs-{server}.json"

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
    """The process tree of `pane` in a popup (process-tree.sh, prefix+P)."""
    script = Path(__file__).with_name("process-tree.sh")
    if not script.exists():
        tmux("display-message", "vtabs: process-tree.sh not installed")
        return
    tmux(
        "display-popup", "-E", "-w", "90%", "-h", "85%", "-t", pane,
        "-d", "#{pane_current_path}", f"{shlex.quote(str(script))} {shlex.quote(pane)}",
    )  # fmt: skip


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
    `selected` is True, False or "parent" (an ssh window whose remote window
    is the selection: a softer highlight, see paint)."""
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
    mark = HARNESSES.get(win.get("harness"))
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
        (win["index"].rjust(idx_w), idx_sgr),
        *([(" " + mark[0], f"38;5;{mark[1]}")] if mark else []),
        (" " + label, text_sgr),
        (extra, "38;5;242"),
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
        line = f"\x1b[0;{base}m"
        used = 0
        for text, sgr in segs:
            text = clip(text, max(cols - used, 0))
            used += cells(text)
            line += f"\x1b[0;{base}{';' + sgr if sgr else ''}m{text}"
        line += f"\x1b[0;{base}m" + " " * max(cols - used, 0)
        lines.append(line)
    return "\x1b[H" + "\x1b[0m\r\n".join(lines) + "\x1b[0m\x1b[J"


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

    def go(self, wid, stay):
        """Show window `wid`; keep focus in its sidebar if `stay`."""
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
            args += [";", "select-pane", "-t", dest["pane_id"]]
        tmux(*args)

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
                            if local != key(self.me):
                                self.go(local, stay=False)
                            elif local != keyboard_target:
                                tmux("switch-client", "-t", local)
                            process_popup(pane)
                        elif target.startswith("remote|"):
                            local = parse_remote_target(target)[3]
                            if local in self.remotes:
                                remote_select(target, self.remotes[local]["conn"])
                            if local and local != key(self.me):
                                self.go(local, stay=False)
                            elif local and local != keyboard_target:
                                tmux("switch-client", "-t", local)
                        elif ":" in target:  # "$session:@window", else a session
                            if target != key(self.me):
                                self.go(target, stay=False)
                            elif target != keyboard_target:
                                # back() changed this window's focus, but a
                                # prior key already switched the client away.
                                tmux("switch-client", "-t", target)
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
    server = hashlib.sha1(SOCKET.encode()).hexdigest()[:8]
    stamp = cache_dir() / f"heal-{server}"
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
    """{pane_pid: {host, conn, argv_session}} for ssh/mosh/autossh panes."""
    if not any(p["pane_current_command"] in SSH_COMMANDS for p in panes):
        return {}
    out = subprocess.run(
        ["ps", "-ax", "-o", "pid=,ppid=,command="], capture_output=True, text=True
    ).stdout
    return parse_remote_children(out, panes)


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
):
    """The remote session a local ssh/mosh pane shows.

    The title names it when the remote tmux puts the session in it. A tmux
    started over ssh only titles "win @ host": then it is a session with a
    client attached whose current window has that name, at the local pane's
    size (the remote client is that pane), disambiguated when needed via the
    pane's remote status line, ssh/mosh argv, unclaimed sibling sessions, the
    one seen before if it still fits, else the most recently active one."""
    named = remote_session(title)
    if not panes:  # no poll yet (or failing): nothing to check a name against
        # In a "win @ host" title, "[wip] notes" is likely a window's name.
        trusted = named if title_window(title) is None else None
        return trusted or argv_session or previous or None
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
    sizes, active, client_counts = {}, {}, {}
    for c in clients:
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
    if not win_matched and client_counts and claimed_counts:
        unclaimed_pool = [s for s in candidates if client_counts.get(s, 0) > claimed_counts.get(s, 0)]
        candidates = unclaimed_pool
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
    return POLL_COMMAND.format(panes=shlex.quote(panes), clients=shlex.quote(clients))


# Columns of caches written before window_name (e.g. kept disconnected trees).
# Cache files written by older versions: before @agent-refs, and before window_name.
OLD_LAYOUTS = (
    [f for f in FIELDS if f != "@agent-refs"],
    [f for f in FIELDS if f not in ("@agent-refs", "window_name")],
)
LAYOUTS = {len(fields): fields for fields in (FIELDS, *OLD_LAYOUTS)}


def parse_remote(text, host):
    """(panes marked remote, clients) of a poll's output."""
    panes, clients = [], []
    for line in text.splitlines():
        values = line.split(SEP)
        if len(values) in LAYOUTS:
            pane = dict(zip(LAYOUTS[len(values)], values))
            pane.setdefault("window_name", "")
            pane.setdefault("@agent-refs", "")
            pane["sidebar"] = is_sidebar(pane)
            pane["remote"] = host
            panes.append(pane)
        elif values[0] == "client" and len(values) == len(CLIENT_FIELDS) + 1:
            session, cols, rows, activity = values[1:]
            act = int(activity) if activity.isdigit() else 0
            clients.append({"session": session, "size": f"{cols}x{rows}", "activity": act})
    return panes, clients


def load_remote(host, now, ckey=None, stale_ok=False, clients=False):
    """The host's cached panes (marked remote), or None if missing or stale;
    with clients, (panes, clients)."""
    path = cache_dir() / f"remote-{ckey or host}.tsv"
    try:
        if not stale_ok and now - path.stat().st_mtime > REMOTE_STALE:
            return (None, []) if clients else None
        text = path.read_text()
    except OSError:
        return (None, []) if clients else None
    found = parse_remote(text, host)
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
            if p["pane_current_command"] in SSH_COMMANDS
        )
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
            if target and p["pane_current_command"] in SSH_COMMANDS:
                host, conn = target
                ckey = conn_key(host, conn)
                remote, clients = load_remote(host, now, ckey, clients=True)
                live.append((p, host, conn, ckey, remote, clients))
            elif p.get("@vtabs-ssh") and p["pane_current_command"] not in SSH_COMMANDS:
                if lost := self.lost(p, now):
                    out.setdefault(key(p), lost)
        claimed, resolved = {}, {}
        for p, host, conn, ckey, remote, clients in live:
            if p["pane_id"] in resolved:
                continue  # linked window: same pane listed in multiple sessions
            sess = pick_session(
                p["pane_title"], remote, clients, f"{p['pane_width']}x{p['pane_height']}", strict=True
            )
            if sess:
                resolved[p["pane_id"]] = sess
                claimed.setdefault(ckey, {}).setdefault(sess, set()).add(p["pane_id"])
        for p, host, conn, ckey, remote, clients in live:
            session = resolved.get(p["pane_id"])
            if session is None and p["pane_id"] not in resolved:
                old = (p.get("@vtabs-ssh", "").split("|", 2) + ["", ""])[:3]
                counts = {s: len(pids) for s, pids in claimed.get(ckey, {}).items()}
                session = pick_session(
                    p["pane_title"], remote, clients,
                    f"{p['pane_width']}x{p['pane_height']}",
                    previous=old[2] if old[1] == ckey and old[2] else None,
                    argv_session=self.argv_sessions.get(p["pane_pid"]),
                    claimed=counts,
                    status_probe=self._probe_status,
                    pane_id=p["pane_id"],
                )  # fmt: skip
                resolved[p["pane_id"]] = session
                if session:
                    claimed.setdefault(ckey, {}).setdefault(session, set()).add(p["pane_id"])
            out[key(p)] = {
                "host": host, "conn": conn, "session": session, "panes": remote,
                "failed": ckey in self.failed, "pane": p["pane_id"],
            }  # fmt: skip
            # host|key|session: no tab (the snapshot separator); host and key hold no "|"
            tag = "|".join((host, ckey, session or ""))
            if p.get("@vtabs-ssh") != tag or p.get("@vtabs-ssh-lost"):
                tmux(
                    "set-option", "-p", "-t", p["pane_id"], "@vtabs-ssh", tag, ";",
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
    server = hashlib.sha1(SOCKET.encode()).hexdigest()[:8]
    return cache_dir() / f"remote-lost-{server}-{pane.lstrip('%')}-{at}.tsv"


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
        server = hashlib.sha1(SOCKET.encode()).hexdigest()[:8]
        return cache_dir() / f"widget-{server}.txt"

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
        try:
            text = self.path().read_text(errors="replace")
        except OSError:
            return []
        return [sgr_segments(" " + line, cols) for line in text.splitlines()[:6]]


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
        server = hashlib.sha1(SOCKET.encode()).hexdigest()[:8]
        return cache_dir() / f"remotes-{server}.json"

    @classmethod
    def read(cls, now):
        """The published remotes, or None if no sidebar is visible to keep
        them current."""
        try:
            path = cls.path()
            if now - path.stat().st_mtime > SHARED_FRESH:
                return None
            found = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        for info in found.values():  # JSON made the ssh args a list
            if info.get("conn") is not None:
                info["conn"] = tuple(info["conn"])
        return found

    def publish(self, bar, now):
        data = json.dumps(bar.remotes, sort_keys=True)
        mono = time.monotonic()
        if data != self.written or mono - self.written_at > SHARED_FRESH / 2:
            path = self.path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.part")
            tmp.write_text(data)
            os.replace(tmp, path)
            self.written, self.written_at = data, mono
        sig = shown_signature(bar.panes, bar.remotes, bar.widget, bar.procs, now)
        if sig != self.sig:
            if self.sig is not None:
                wake_others(bar.panes, bar.me["window_id"])
            self.sig = sig


def shown_signature(panes, remotes, widget, procs, now):
    """Everything a sidebar shows apart from which row is its own: changes
    to this are what hidden sidebars must repaint for."""
    wins = []
    for wid, wpanes in windows(panes, per_session=True).items():
        info = window_info(wpanes)
        if info:
            first = wpanes[0]
            wins.append((
                wid, first["session_name"], first["window_index"], first["window_bell_flag"],
                info["label"], info["state"], info["extra"], info["harness"], info["ref"],
                age(info["since"], now) if info["state"] else "",
            ))  # fmt: skip
    remote = {}
    for wid, info in sorted(remotes.items()):
        rows = [
            (p["session_name"], p["window_id"], p["window_index"], p["window_active"],
             pane_label(p), state_of(p), age(p.get("@agent-state-since", ""), now), harness(p),
             shown_ref(p))
            for p in info.get("panes") or [] if not p["sidebar"]
        ]  # fmt: skip
        remote[wid] = (info["host"], info["session"], info.get("lost"), info.get("failed"), rows)
    return json.dumps([wins, remote, widget, procs], sort_keys=True, default=str)


def wake_others(panes, own_window):
    """Wake every sidebar but this window's (one tmux call)."""
    args = []
    for wid in sorted({p["window_id"] for p in panes if p["sidebar"]} - {own_window}):
        args += ["wait-for", "-S", f"vtabs-{wid}", ";"]
    if args:
        tmux(*args[:-1])


def render():
    pane = os.environ["TMUX_PANE"]
    if not enabled() and not option("@vtabs-suspended"):
        tmux("kill-pane", "-t", pane)  # e.g. restored by resurrect after a toggle off
        return
    tmux(
        "set-option", "-p", "-t", pane, "@vtabs", "1", ";",
        "set-option", "-p", "-t", pane, "window-style", "bg=colour233", ";",
        "set-option", "-p", "-t", pane, "window-active-style", "bg=colour233",
    )  # fmt: skip
    out = sys.stdout
    # Title marks the pane for resurrect; hide cursor; no autowrap; SGR mouse
    # and focus reports so clicks and focus changes reach this process.
    out.write("\x1b]2;vtabs\x1b\\\x1b[?25l\x1b[?7l\x1b[?1000h\x1b[?1006h\x1b[?1004h\x1b[2J")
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
        # SIGHUP: tmux closed the pane (kill-pane/kill-window, from a hook,
        # a script, or a test that reached this server instead of its own).
        note_exit(pane, f"signal {signal.Signals(sig).name}")
        raise SystemExit(128 + sig)

    signal.signal(signal.SIGHUP, killed)
    signal.signal(signal.SIGTERM, killed)

    bar = Sidebar(pane)
    remotes, widget, scan, common = Remotes(), Widget(), Procs(), Shared()
    at_shell = {}  # clear_stale(): pane id -> first seen back at a shell
    watching = False  # visible on the previous pass: at_shell is continuous
    waiter, channel, last = None, None, None
    # Deterministic per-pane jitter so hidden sidebars do not wake in lockstep.
    hidden_every = HIDDEN_EVERY + (int(hashlib.sha1(pane.encode()).hexdigest()[:4], 16) % 11 - 5)
    last_sweep = time.monotonic()
    try:
        while bar.update():
            try:  # a busy server must never close the sidebar
                now = int(time.time())
                refresh_options()
                if bar.visible():
                    mark_seen(bar.panes)  # e.g. a turn finishing while watched
                remotes_ok = False
                try:  # extras: a failure keeps the last good view (never flash blank)
                    shared = None if bar.visible() else Shared.read(now)
                    if shared is None:
                        remotes.discover(bar.panes)
                        if bar.visible():
                            remotes.poll()
                        else:
                            remotes.collect()
                        bar.remotes = remotes.view(bar.panes, now)
                    else:
                        remotes.collect()  # still reap any poll started before hiding
                        bar.remotes = shared
                    remotes_ok = True
                except Exception:
                    note_error()
                try:
                    if bar.visible():
                        state = widget_state(bar.panes, bar.me, bar.remotes, now)
                        sig = json.dumps([state["windows"], state["width"]], sort_keys=True)
                        widget.maybe_run(state, sig)
                    else:
                        widget.collect()
                    bar.widget = widget.lines(bar.size()[0] - 1)
                except Exception:
                    note_error()
                try:
                    if bar.visible():
                        scan.maybe_run()
                    else:
                        scan.collect()
                    bar.procs = scan.view(now)
                except Exception:
                    note_error()
                try:
                    if bar.visible():  # e.g. agy exited (it has no session-end hook)
                        if not watching:
                            at_shell.clear()  # hidden meanwhile: unseen changes, time afresh
                        # Only a fresh scan counts as evidence (view() returns {} when stale).
                        fresh = scan.mtime if scan.mtime and now - scan.mtime <= PROC_STALE else 0
                        clear_stale(bar.panes, now, at_shell, bar.procs, fresh)
                    watching = bar.visible()
                except Exception:
                    note_error()
                try:  # maintenance: a failure must not blank the extras above
                    heal(bar.panes, now)
                    if bar.visible() and time.monotonic() - last_sweep > 300:
                        last_sweep = time.monotonic()
                        sweep_parts()
                except Exception:
                    note_error()
                chan = f"vtabs-{bar.me['window_id']}"
                if waiter is None or waiter.poll() is not None or chan != channel:
                    if waiter and waiter.poll() is None:
                        waiter.kill()
                        waiter.wait()
                    channel = chan
                    waiter = subprocess.Popen(
                        ["tmux", "-S", SOCKET, "wait-for", channel],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                    )
                if bar.visible() and remotes_ok:  # never publish a view that failed
                    try:  # hidden sidebars: same remotes, and repaint on any change
                        common.publish(bar, now)
                    except Exception:
                        note_error()
                focused = bar.focused()
                rows = build(
                    bar.panes, bar.me, *bar.size(), focused, now, bar.remotes, bar.widget, bar.procs,
                    hidden=not bar.visible(),
                )
                bar.last_rows = rows
                frame = paint(rows, bar.size()[0], focused)
                if frame != last:
                    # Synchronized output (DEC mode 2026) prevents half-drawn flicker.
                    out.write("\x1b[?2026h" + frame + "\x1b[?2026l")
                    out.flush()
                    last = frame
                # A hidden sidebar's last frame is what tmux shows the moment its
                # window is selected, before this process can react: keep it
                # current (ages, widget) instead of sleeping until woken.
                timeout = 0.05 if bar.pending.endswith(b"\x1b") else (1 if bar.visible() else hidden_every)
                ready = select.select([0, waiter.stdout, wake_r], [], [], timeout)[0]
                if not ready and bar.pending:
                    bar.keys(b"", flush=True)
                if 0 in ready:
                    try:
                        data = os.read(0, 4096)
                    except BlockingIOError:
                        data = b""
                    if data:
                        bar.keys(data)
                if waiter.stdout in ready:
                    waiter.stdout.read()
                    waiter.wait()
                if wake_r in ready:
                    os.read(wake_r, 512)
                    last = None  # resized: repaint
            except Exception:  # tmux busy (5 s), fork failing...: skip this pass
                note_error()
                time.sleep(0.5)
    except Exception:
        note_error()
        note_exit(pane, "crashed: " + traceback.format_exc())
        raise
    finally:
        remotes.cleanup()
        widget.cleanup()
        scan.cleanup()
        if waiter and waiter.poll() is None:
            waiter.kill()
            waiter.wait()


# ---------------------------------------------------------------- commands


def refresh():
    """Wake every sidebar, e.g. after windows were added or closed."""
    ids = {p["window_id"] for p in snapshot() if p["sidebar"]}
    args = []
    for wid in sorted(ids):
        args += ["wait-for", "-S", f"vtabs-{wid}", ";"]
    if args:
        tmux(*args[:-1])


def ensure(target=None):
    if not enabled():
        return
    script = shlex.quote(os.path.abspath(__file__))
    cmd = f"exec python3 {script} {shlex.quote(SOCKET)} render"
    split = f"split-window -fhbd -l {width()} -t "
    for wid, wpanes in windows(snapshot()).items():
        if target and wid != target:
            continue
        if any(p["sidebar"] for p in wpanes):
            continue
        # Check and split in one queued tmux command: hooks and config
        # reloads can run ensure concurrently. -f full height, -h left/right,
        # -b on the left, -d keep focus.
        tmux("if-shell", "-F", "-t", wid, HAS_SIDEBAR, "", split + f"{wid} {tmux_quote(cmd)}")
    refresh()


def tmux_quote(text):
    """Quote for tmux's command parser (double quotes expand $ and ~)."""
    for char in '\\"$':
        text = text.replace(char, "\\" + char)
    return f'"{text}"'


def toggle():
    if option("@vtabs-enabled") == "on":
        tmux("set-option", "-g", "@vtabs-enabled", "off")
        for pane in snapshot():
            if pane["sidebar"]:
                tmux("kill-pane", "-t", pane["pane_id"])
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
    for wpanes in windows(snapshot()).values():
        if not any(not p["sidebar"] for p in wpanes):
            tmux("kill-window", "-t", wpanes[0]["window_id"])
    refresh()


def fit():
    w = str(width())
    for pane in snapshot():
        if pane["sidebar"] and pane["pane_width"] != w:
            tmux("resize-pane", "-t", pane["pane_id"], "-x", w)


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
    """An attention state (done/blocked/error) not yet shown. Only done dims
    when seen (state_of); a seen blocked/error stays bright but is skipped
    by `latest`, so repeated prefix+g walks on to older ones."""
    since = pane["@agent-state-since"]
    return (
        not pane["sidebar"] and effective(pane) in ATTENTION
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
AGENT_OPTIONS = ("@agent-state", "@agent-state-since", "@agent-seen", "@agent-harness")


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


def find(text="", *flags):
    """Go to the pane whose agent session touched a PR/issue (vtabs-find.sh,
    Raycast). Prints what it found; exits 1 if nothing matched."""
    query = parse_ref(text)
    if not query:
        print(f"not a PR/issue: {text!r} (want a URL, owner/repo#N or repo#N)")
        raise SystemExit(2)
    now = int(time.time())
    remotes = Shared.read(now) or {}
    matches = find_matches(query, snapshot(), remotes)
    name = f"{query[1]}#{query[2]}"
    if not matches:
        print(f"no agent session has touched {name}")
        raise SystemExit(1)
    if "--list" not in flags:
        acted, when, p, target = matches[0]
        if target.startswith("remote|"):
            # The matched remote pane, and locally the ssh pane showing it.
            local = parse_remote_target(target)[3]
            remote_select(target, remotes[local]["conn"], p["pane_id"])
            ssh_pane = remotes[local].get("pane")
            done = tmux("switch-client", "-t", local, *([";", "select-pane", "-t", ssh_pane] if ssh_pane else []))
        else:
            done = tmux("switch-client", "-t", target, ";", "select-pane", "-t", p["pane_id"])
        if done.returncode:  # no client to switch, or the pane is gone
            print(f"found {name} but could not switch: {done.stderr.strip() or 'tmux failed'}")
            raise SystemExit(3)
    for acted, when, p, target in matches:
        where = f"{p['remote']}:" if p.get("remote") else ""
        ago = age(str(when), now)
        print(f"{where}{p['session_name']}:{p['window_index']} {pane_label(p)} "
              f"({'acted' if acted else 'viewed'} {'just now' if ago == 'now' else ago + ' ago'})")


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
        "refresh": refresh,
        "tidy": tidy,
        "fit": fit,
        "latest": latest,
        "expire": expire,
        "seen": seen,
        "adopt": adopt,
        "find": find,
        "render": render,
        "procs": procs,
    }
    if command not in commands:
        raise SystemExit(__doc__)
    if command in ("render", "procs", "find"):  # the sidebar program, its scan, and find's output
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
