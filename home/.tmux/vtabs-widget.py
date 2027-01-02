#!/usr/bin/env python3
"""Default bottom widget for the vtabs sidebar (see vtabs.py, @vtabs-widget).

Reads the sidebar state as JSON on stdin, prints up to two dim lines of
global numbers (per-session ones are in Claude Code's own statusline):

    7d 65% · 9 sessions $41 · 2 working · 1 waiting   (open Claude sessions)
    8h45 active · work 6h41 · agents 4h35             (ActivityWatch, today)

Replace it with any command: `set -g @vtabs-widget 'my-command'` gets the same
JSON ({now, width, limits, windows: [{target, session, index, label, state,
since, host, claude}]}) and its stdout lines are shown (SGR colours ok). The
output is shared by every sidebar of the tmux server, so it cannot depend on
which window is shown.

The AW line queries aw-server (AW_URL, default localhost:5600) at most every
AW_TTL seconds, caching the result; "agents" is focused, not-AFK time on
windows whose title carries a Claude Code status glyph, i.e. the global
version of the statusline's per-session eye time. Only total, Work and agent
time are shown, never other category names.

Extra lines: every executable in ~/.config/tmux-vtabs/widget.d/ (sorted by
name) adds the first line of its output. Each runs detached in the background
at most every PLUGIN_TTL seconds, failed runs included (killed after
PLUGIN_TIMEOUT, with everything it started); the widget
shows the cached line meanwhile, and drops it once older than PLUGIN_MAX_AGE.
Lines without their own SGR colours are shown dim. Keep private numbers in the
plugin, not here.
"""

import datetime
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

AW_URL = os.environ.get("AW_URL", "http://localhost:5600")
AW_TTL = 60
AW_REST = 900  # after a question without an answer: aw-server goes on working on it
DAY_STARTS = 4  # hour; matches aw-webui's default "start of day"
COLOURS = {"working": 229, "waiting": 110}
DIM, LABEL = 242, 246
PLUGIN_TTL = 300
PLUGIN_TIMEOUT = 120
PLUGIN_MAX_AGE = 3600


def cache_dir():
    return Path(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "tmux-vtabs")


def plugin_dir():
    return Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "tmux-vtabs", "widget.d")


def c(code, text, bold=False):
    return f"\x1b[{'1;' if bold else ''}38;5;{code}m{text}\x1b[0m"


def number(value):
    """A number from an option string ("65", "65.4"); None if empty or not one."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def hm(secs):
    secs = int(float(secs or 0))
    return f"{secs // 3600}h{secs % 3600 // 60:02d}" if secs >= 3600 else f"{secs // 60}m"


def agents(state):
    """Totals over open Claude sessions: the 7-day limit, their spend, what runs."""
    sessions = [w for w in state["windows"] if w.get("claude")]
    parts = []
    pct = number(state.get("limits", {}).get("seven_day_pct"))
    if pct is not None:
        parts.append(c(203 if pct >= 90 else 214 if pct >= 75 else DIM, f"7d {pct:.0f}%"))
    if sessions:
        cost = sum(number(w["claude"].get("cost_usd")) or 0 for w in sessions)
        noun = "session" if len(sessions) == 1 else "sessions"
        # Whole dollars, cents below $1; a non-zero spend never reads as "$0".
        spent = (
            "" if not cost else " <$0.01" if cost < 0.005
            else f" ${cost:.2f}" if cost < 1 else f" ${cost:.0f}"
        )  # fmt: skip
        parts.append(c(DIM, f"{len(sessions)} {noun}{spent}"))
    for name in ("working", "waiting"):
        n = sum(1 for w in state["windows"] if w["state"] == name)
        if n:
            parts.append(c(COLOURS[name], f"{n} {name}"))
    return c(DIM, " · ").join(parts)


def aw_query():
    host = socket.gethostname()
    classes = json.load(urllib.request.urlopen(f"{AW_URL}/api/0/settings/classes", timeout=3))
    cats = [[k["name"], k["rule"]] for k in classes if k.get("rule", {}).get("type") != "none"]
    now = datetime.datetime.now().astimezone()
    start = now.replace(hour=DAY_STARTS, minute=0, second=0, microsecond=0)
    if now < start:
        start -= datetime.timedelta(days=1)
    query = [
        f'w = flood(query_bucket("aw-watcher-window_{host}"));',
        f'a = filter_keyvals(flood(query_bucket("aw-watcher-afk_{host}")), "status", ["not-afk"]);',
        "w = filter_period_intersect(w, a);",
        f"w = categorize(w, {json.dumps(cats)});",
        # Claude Code puts a status glyph (✳, or a braille spinner) before its title.
        'agents = filter_keyvals_regex(w, "title", "[✳⠀-⣿] ");',
        'cats = merge_events_by_keys(w, ["$category"]);',
        'RETURN = {"total": sum_durations(w), "agents": sum_durations(agents), "cats": cats};',
    ]
    body = json.dumps({"timeperiods": [f"{start.isoformat()}/{now.isoformat()}"], "query": query})
    req = urllib.request.Request(f"{AW_URL}/api/0/query/", body.encode(), {"Content-Type": "application/json"})
    r = json.load(urllib.request.urlopen(req, timeout=10))[0]
    # Keep only the Work total: other category names never reach the cache.
    work = sum(e["duration"] for e in r["cats"] if e["data"]["$category"][:1] == ["Work"])
    return {"total": r["total"], "agents": r["agents"], "work": work}


def aw(now):
    path = cache_dir() / "widget-aw.json"
    try:
        cached = json.loads(path.read_text())
    except (OSError, ValueError):
        cached = {}
    if now - cached.get("at", 0) > (AW_REST if cached.get("error") else AW_TTL):
        try:
            cached = {"at": now, **aw_query()}
        except Exception:
            cached = {"at": now, "error": True}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cached))
        except OSError:
            pass
    if cached.get("error") or not cached.get("total"):
        return ""
    parts = [c(LABEL, hm(cached["total"])) + c(DIM, " active")]
    if cached.get("work"):
        parts.append(c(DIM, "work ") + c(LABEL, hm(cached["work"])))
    if cached.get("agents"):
        parts.append(c(DIM, "agents ") + c(219, hm(cached["agents"])))
    return c(DIM, " · ").join(parts)


def mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def plugins(now):
    """Cached first lines of widget.d plugins; refreshes stale ones in the background."""
    try:
        exes = sorted(e for e in plugin_dir().iterdir() if e.is_file() and os.access(e, os.X_OK))
    except OSError:
        return []
    cache = cache_dir() / "widget.d"
    lines = []
    for exe in exes:
        out, lock, tried = (cache / f"{exe.name}.{ext}" for ext in ("txt", "lock", "tried"))
        made = mtime(out)
        last = max(t for t in (made, mtime(tried), 0) if t is not None)
        locked = mtime(lock)
        if locked is not None and now - locked > PLUGIN_TIMEOUT + 60:
            lock.unlink(missing_ok=True)
            locked = None
        if now - last > PLUGIN_TTL and locked is None:
            try:
                cache.mkdir(parents=True, exist_ok=True)
                tried.touch()
                subprocess.Popen(
                    [sys.executable, __file__, "--run-plugin", str(exe), str(out), str(lock)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError:
                pass
        if made is None or now - made > PLUGIN_MAX_AGE:
            continue
        try:
            line = out.read_text().splitlines()[0].strip()
        except (OSError, IndexError):
            continue
        if line:
            lines.append(line if "\x1b[" in line else c(DIM, line))
    return lines


def run_plugin(exe, out, lock):
    """Runs one plugin under a lock file; replaces its cached output only on success."""
    out, lock = Path(out), Path(lock)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return
    os.close(fd)
    tmp = out.with_suffix(".tmp")
    try:
        with open(tmp, "wb") as fh:
            proc = subprocess.Popen(
                [exe], stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.DEVNULL, start_new_session=True
            )
            try:
                code = proc.wait(timeout=PLUGIN_TIMEOUT)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                return
        if code == 0 and tmp.read_text(errors="replace").strip():
            tmp.replace(out)
    except OSError:
        pass
    finally:
        lock.unlink(missing_ok=True)


def main():
    if sys.argv[1:2] == ["--run-plugin"]:
        run_plugin(*sys.argv[2:5])
        return
    try:
        state = json.load(sys.stdin)
    except ValueError:
        return
    now = int(state.get("now") or time.time())
    for line in (agents(state), aw(now), *plugins(now)):
        if line:
            print(line)


if __name__ == "__main__":
    main()
