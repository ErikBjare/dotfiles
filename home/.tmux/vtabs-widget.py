#!/usr/bin/env python3
"""Default bottom widget for the vtabs sidebar (see vtabs.py, @vtabs-widget).

Reads the sidebar state as JSON on stdin, prints up to four dim lines:

    recent   2m + Bob cost page · 9m + Gptmail erbot · 14m ! Goldfish
    claude   Opus 5.5 · ctx 27% · $7.46 · cache 54m      (this window)
    agents   open $41.20 · 7d 65% · ~4 …1
    aw       8h45 active · work 6h41 · agents 4h35       (ActivityWatch, today)

Replace it with any command: `set -g @vtabs-widget 'my-command'` gets the same
JSON ({now, width, limits, windows: [{target, session, index, label, state,
since, current, host, claude}]}) and its stdout lines are shown (SGR colours ok).

The AW line queries aw-server (AW_URL, default localhost:5600) at most every
AW_TTL seconds, caching the result; "agents" is focused, not-AFK time on
windows whose title carries a Claude Code status glyph, i.e. the global
version of the statusline's per-session eye time. Only total, Work and agent
time are shown, never other category names.
"""

import datetime
import json
import os
import socket
import sys
import time
import urllib.request
from pathlib import Path

AW_URL = os.environ.get("AW_URL", "http://localhost:5600")
AW_TTL = 60
DAY_STARTS = 4  # hour; matches aw-webui's default "start of day"
GLYPHS = {
    "blocked": ("!", 221),
    "error": ("x", 196),
    "working": ("~", 229),
    "waiting": ("…", 110),
    "done": ("+", 123),
    "seen": ("+", 242),
    "idle": (".", 245),
}
DIM, LABEL = 242, 246


def c(code, text, bold=False):
    return f"\x1b[{'1;' if bold else ''}38;5;{code}m{text}\x1b[0m"


def number(value):
    """A number from an option string ("65", "65.4"); None if empty or not one."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def ago(since, now):
    if not str(since).isdigit():
        return ""
    secs = max(now - int(since), 0)
    if secs < 60:
        return "now"
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= size:
            return f"{secs // size}{unit}"


def hm(secs):
    secs = int(float(secs or 0))
    return f"{secs // 3600}h{secs % 3600 // 60:02d}" if secs >= 3600 else f"{secs // 60}m"


def short(label, n=16):
    return label if len(label) <= n else label[: n - 1] + "…"


def recent(state, now):
    """The newest finished/blocked/waiting windows: where the last dings were."""
    wins = [
        w for w in state["windows"]
        if w["state"] in ("done", "seen", "blocked", "error", "waiting")
        and str(w["since"]).isdigit() and not w["current"]
    ]  # fmt: skip
    wins.sort(key=lambda w: -int(w["since"]))
    parts = []
    for w in wins[:3]:
        glyph, colour = GLYPHS[w["state"]]
        parts.append(c(DIM, ago(w["since"], now) + " ") + c(colour, glyph) + " " + c(LABEL, short(w["label"])))
    return c(DIM, "recent ") + c(DIM, " · ").join(parts) if parts else ""


def claude(state, now):
    """This window's Claude Code session, from the statusline's tmux export."""
    cur = next((w for w in state["windows"] if w["current"] and w.get("claude")), None)
    if not cur:
        return ""
    cc = cur["claude"]
    parts = [c(LABEL, cc["model"])]
    if cc.get("context_pct"):
        parts.append(c(DIM, f"ctx {cc['context_pct']}%"))
    if number(cc.get("cost_usd")):
        parts.append(c(DIM, f"${number(cc['cost_usd']):.2f}"))
    exp = number(cc.get("cache_expires_at"))
    if exp is not None and exp > now:
        parts.append(c(80, f"cache {hm(exp - now)}"))
    elif exp is not None:
        parts.append(c(111, "cache cold"))
    return c(DIM, " · ").join(parts)


def agents(state):
    """Totals over open sessions: spend, the 7-day limit, what is running."""
    cost = sum(number(w["claude"]["cost_usd"]) or 0 for w in state["windows"] if w.get("claude"))
    parts = []
    if cost:
        parts.append(c(DIM, f"open ${cost:.2f}"))
    pct = number(state.get("limits", {}).get("seven_day_pct"))
    if pct is not None:
        parts.append(c(203 if pct >= 90 else 214 if pct >= 75 else DIM, f"7d {pct:.0f}%"))
    for name in ("working", "waiting"):
        n = sum(1 for w in state["windows"] if w["state"] == name)
        if n:
            glyph, colour = GLYPHS[name]
            parts.append(c(colour, f"{glyph}{n}"))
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
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    path = Path(base, "tmux-vtabs", "widget-aw.json")
    try:
        cached = json.loads(path.read_text())
    except (OSError, ValueError):
        cached = {}
    if now - cached.get("at", 0) > AW_TTL:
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


def main():
    try:
        state = json.load(sys.stdin)
    except ValueError:
        return
    now = int(state.get("now") or time.time())
    for line in (recent(state, now), claude(state, now), agents(state), aw(now)):
        if line:
            print(line)


if __name__ == "__main__":
    main()
