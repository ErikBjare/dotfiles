#!/usr/bin/env python3
"""Claude Code status line (erb's personal config), also used by gptme-tui.

Line 1: model·effort │ dir ⎇ branch │ context % │ cost │ +/- lines │ duration
Line 2: session name │ 👁 eye time (per day if it spans days) · turns · steps ($/step) · tool-call summary │ prompt-cache state

Reads the status JSON on stdin. Turn/step/tool counts come from tailing the transcript
incrementally (offset cached per session), so renders stay cheap on long sessions.
Debug: the last input is saved to /tmp/claude-statusline-input.json.
Inside tmux it also publishes a few numbers as tmux options for the vtabs sidebar
widget (export_tmux).

gptme-tui (`[tui] statusline = "python3 ~/.claude/scripts/statusline.py"` in
~/.config/gptme/config.toml) sends the same fields where they map, plus a "gptme" block
with state, queue length and turn/step/tool counts, used instead of a transcript.

Eye time = not-AFK time with this session's pane focused, from ActivityWatch. Claude Code
sets the pane title to "<spinner> <session_name>", which tmux passes into the terminal
window title as "[#S] <title> (<path>)" (see ~/.tmux/master.conf), so we match on that.
AW is asked in a detached background process, by one session for all of them (eye_days), and
renders read the cached value.
"""

import fcntl
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta
from datetime import time as dtime

CACHE_DIR = os.path.join(os.environ.get("TMPDIR", "/tmp"), "claude-statusline")
AW_URL = os.environ.get("AW_URL", "http://localhost:5600")
EYE_TTL = 60
AW_REST = 900  # seconds without questions after one that ActivityWatch did not answer


def c(code: int, s: str, bold: bool = False) -> str:
    return f"\033[{'1;' if bold else ''}38;5;{code}m{s}\033[0m"


DIM = 244
SEP = c(238, " │ ")


def ctx_color(pct: float) -> int:
    if pct < 40:
        return 78  # green
    if pct < 60:
        return 149  # lime
    if pct < 75:
        return 220  # yellow
    if pct < 90:
        return 208  # orange
    return 196  # red


def tokens(n: float) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1000:
        return f"{n / 1000:.0f}k"
    return str(int(n))


def duration(ms: float) -> str:
    s = int(ms / 1000)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, _ = divmod(s, 60)
    if d:
        return f"{d}d{h}h"
    if h:
        return f"{h}h{m:02d}m"
    return f"{m}m"


def cost_color(usd: float) -> int:
    if usd < 1:
        return 114
    if usd < 5:
        return 186
    if usd < 20:
        return 215
    if usd < 50:
        return 209
    return 197


def git_info(cwd: str) -> str:
    try:
        out = subprocess.run(
            # no-optional-locks: don't contend for index.lock with the agent's own git calls;
            # ignore dirty submodules: scanning them made this ~0.6s on activitywatch
            ["git", "--no-optional-locks", "-C", cwd, "status", "--porcelain=v1",
             "--branch", "--no-ahead-behind", "--ignore-submodules=dirty"],
            capture_output=True, text=True, timeout=1,
        )
        if out.returncode != 0:
            return ""
        lines = out.stdout.splitlines()
        head = lines[0][3:] if lines else ""
        branch = head.split("...")[0].replace("No commits yet on ", "")
        dirty = len(lines) - 1
        s = c(141, f"⎇ {branch}")
        if dirty:
            s += c(203, f" ●{dirty}")
        return s
    except Exception:
        return ""


CACHE_VERSION = 4


def is_prompt(entry: dict) -> int:
    """+1 for a user prompt, -1 to retract a local slash command, else 0.

    Local commands (/model, /config) log `<command-name>` then `<local-command-stdout>`;
    skill commands (/journal) log `<command-name>` and no stdout, so they stay counted.
    """
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain"):
        return 0
    if entry.get("isCompactSummary"):
        return 0
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return 0
        content = next((b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"), "")
    if not isinstance(content, str):
        return 0
    text = content.lstrip()
    if text.startswith("<local-command-stdout>"):
        return -1
    if text.startswith((
        "<local-command-caveat>", "<local-command-stderr>",  # local slash-command output
        "<task-notification>",  # background agent/shell finished (not a human turn)
        "<bash-input>", "<bash-stdout>", "<bash-stderr>",  # `!` shell passthrough
        "[Request interrupted",
    )):
        return 0
    return 1


def transcript_stats(session_id: str, transcript: str) -> tuple[int, int, Counter]:
    """Count user turns, steps (model API calls) and tool_use blocks, reading only new
    bytes since last render. One assistant message is split over several lines (one per
    content block) sharing a message id, so steps count distinct ids."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    cache_path = os.path.join(CACHE_DIR, f"{session_id}.json")
    state = {"v": CACHE_VERSION, "offset": 0, "counts": {}, "turns": 0, "steps": 0,
             "last_id": None, "path": transcript}
    try:
        with open(cache_path) as f:
            loaded = json.load(f)
        if loaded.get("path") == transcript and loaded.get("v") == CACHE_VERSION:
            state = loaded
    except Exception:
        pass
    counts = Counter(state["counts"])
    turns, steps, last_id = state["turns"], state["steps"], state["last_id"]
    try:
        size = os.path.getsize(transcript)
        if size < state["offset"]:  # rewritten/truncated: rescan
            state["offset"], counts, turns, steps, last_id = 0, Counter(), 0, 0, None
        if size > state["offset"]:
            with open(transcript, "rb") as f:
                f.seek(state["offset"])
                chunk = f.read()
            end = chunk.rfind(b"\n") + 1  # only consume complete lines
            for line in chunk[:end].splitlines():
                is_user = b'"type":"user"' in line
                if not is_user and b'"type":"assistant"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except Exception:
                    continue
                if is_user:
                    turns = max(0, turns + is_prompt(entry))
                    continue
                msg = entry.get("message", {})
                if entry.get("type") != "assistant" or entry.get("isSidechain") or not isinstance(msg, dict):
                    continue
                if msg.get("id") and msg["id"] != last_id:
                    steps, last_id = steps + 1, msg["id"]
                content = msg.get("content") if isinstance(msg, dict) else None
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            counts[block.get("name", "?")] += 1
            state["offset"] += end
            state.update(counts=dict(counts), turns=turns, steps=steps, last_id=last_id)
            with open(cache_path, "w") as f:
                json.dump(state, f)
    except Exception:
        pass
    return turns, steps, counts


def tools_summary(counts: Counter) -> str:
    total = sum(counts.values())
    if not total:
        return ""
    groups = Counter()
    for name, n in counts.items():
        # Claude Code tool names, then gptme's
        if name in ("Edit", "Write", "MultiEdit", "NotebookEdit", "save", "append", "patch", "morph"):
            groups["edit"] += n
        elif name in ("Bash", "shell", "tmux", "ipython"):
            groups["bash"] += n
        elif name in ("Read", "Grep", "Glob", "read"):
            groups["read"] += n
        elif name in ("Agent", "Task", "Workflow", "subagent"):
            groups["agent"] += n
        elif name.startswith("mcp__") or name == "mcp":
            groups["mcp"] += n
        elif name in ("WebFetch", "WebSearch", "browser"):
            groups["web"] += n
    colors = {"edit": 214, "bash": 81, "read": 110, "agent": 177, "mcp": 179, "web": 75}
    parts = [c(colors[k], f"{k} {n}") for k, n in groups.most_common()]
    return c(DIM, f"⚒ {total} ") + c(DIM, "·").join(parts) if parts else c(DIM, f"⚒ {total}")


def cache_info(pc: dict) -> str:
    if not pc or not pc.get("caching_observed"):
        return ""
    if pc.get("warm"):
        left = pc.get("expires_at", 0) - time.time()
        return c(80, f"cache ✓ {duration(left * 1000)}") if left > 0 else c(80, "cache ✓")
    recache = pc.get("recache_tokens_if_cold")
    return c(111, "cache ❄ cold") + (c(DIM, f" ({tokens(recache)} to rewrite)") if recache else "")


def aw_title_regex(name: str) -> str:
    # AW's query parser rejects backslashes, so escape regex specials as [x] classes
    out = "".join(f"[{ch}]" if ch in ".^$*+?{}()|[" else ("." if ch in "]\\" else ch) for ch in name)
    return f" {out} [(]"


def aw_day_start() -> float:
    """AW's startOfDay setting as hours after midnight (4 when it isn't set), so "today" matches AW's day.
    Raises when AW doesn't answer: a guess would be stored with the finished days."""
    try:
        v = json.load(urllib.request.urlopen(f"{AW_URL}/api/0/settings/startOfDay", timeout=5))
        h, m = (int(x) for x in str(v).split(":")[:2])
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        return 4.0
    except ValueError:
        return 4.0
    return h + m / 60


def aw_day(t: float, day_start_h: float) -> date:
    """The AW day a moment belongs to: the local date, minus one before the wall-clock day start."""
    dt = datetime.fromtimestamp(t)
    h, m = divmod(round(day_start_h * 60), 60)
    return dt.date() - timedelta(days=1) if (dt.hour, dt.minute) < (h, m) else dt.date()


def day_periods(start: float, end: float, day_start_h: float) -> list[tuple[str, float, float]]:
    """Split [start, end) at each wall-clock day start (DST-safe); label each piece with its AW day."""
    h, m = divmod(round(day_start_h * 60), 60)
    out = []
    t = start
    while t < end:
        day = aw_day(t, day_start_h)
        nxt = datetime.combine(day + timedelta(days=1), dtime(h, m)).timestamp()
        out.append((day.isoformat(), t, min(nxt, end)))
        t = min(nxt, end)
    return out


def ask_aw(ask):
    """ask(), or None when another session is asking or one got no answer in the last AW_REST seconds.

    aw-server works on one query at a time and, up to v0.14.6, finishes it after the client has gone. 24 sessions that each
    gave up after 10 s and asked again a minute later left 316 queries running and 9.8 GB in use (2027-01-02).
    """
    os.makedirs(CACHE_DIR, exist_ok=True)
    resting = os.path.join(CACHE_DIR, "aw-no-answer")
    with open(os.path.join(CACHE_DIR, "aw.lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None
        try:
            if time.time() - os.path.getmtime(resting) < AW_REST:
                return None
        except OSError:
            pass
        try:
            answer = ask()
        except Exception:
            with open(resting, "w"):
                pass
            return None
        if os.path.exists(resting):
            os.remove(resting)
        return answer


def eye_days(start: float, now: float) -> dict | None:
    """{AW day: {window title: seconds}} from the day of `start` to now: focused, not-AFK time. None if unknown.

    One file for all sessions. A finished day isn't asked for again, today at most every EYE_TTL seconds, so many
    sessions cost aw-server as much as one.
    """
    path = os.path.join(CACHE_DIR, "aw-eye-days.json")

    def load() -> dict:
        try:
            with open(path) as f:
                known = json.load(f)
            return known if "day_start" in known else {}
        except Exception:
            return {}

    def periods(known: dict) -> list:
        h, m = divmod(round(known["day_start"] * 60), 60)
        first = datetime.combine(aw_day(start, known["day_start"]), dtime(h, m)).timestamp()
        return day_periods(first, now, known["day_start"])

    def missing(known: dict) -> list:
        out = []
        for day, a, b in periods(known):
            had = known["days"].get(day)
            at = had["at"] if had and had["from"] == a else 0  # the day's start may have been changed
            # finished: once more an hour after its end, for events that arrived late
            if (at < b or at < b + 3600 <= now) if b < now else now - at >= EYE_TTL:
                out.append((day, a, b))
        return out

    def save(known: dict) -> None:
        keep = {*sorted(known["days"])[-60:], *(day for day, _, _ in periods(known))}
        known["days"] = {day: had for day, had in known["days"].items() if day in keep}
        tmp = f"{path}.{os.getpid()}"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:  # it holds window titles
            json.dump(known, f)
        os.replace(tmp, path)

    def refresh() -> dict:
        known = load()  # another session may have just done it
        if known and not missing(known):
            return known
        known = {"day_start": aw_day_start(), "days": known.get("days", {})}
        ask = missing(known)[::-1]
        for i in range(0, len(ask), 5):  # a few days at a time, kept at once: a long session takes more than one request
            part = ask[i : i + 5]
            for (day, a, _), titles in zip(part, _titles_per_period([(a, b) for _, a, b in part])):
                known["days"][day] = {"at": now, "from": a, "titles": titles}
            save(known)
        return known

    known = load()
    if not known or missing(known):
        known = ask_aw(refresh) or load()
    if not known or any(known["days"].get(day, {}).get("from") != a for day, a, _ in periods(known)):
        return None
    return {day: known["days"][day]["titles"] for day, _, _ in periods(known)}


def _titles_per_period(periods: list[tuple[float, float]]) -> list[dict]:
    host = socket.gethostname()
    query = [
        f'w = flood(query_bucket("aw-watcher-window_{host}"));',
        f'a = filter_keyvals(flood(query_bucket("aw-watcher-afk_{host}")), "status", ["not-afk"]);',
        # only tmux titles, "[session] name (path)": no browser tab or document belongs in the cache file
        # (the dot is the "[", which aw-server-rust can't read as "[[]"; it is checked below)
        'w = filter_keyvals_regex(w, "title", "^.[^]]+[]] .*[(]([~/].*)?[)]$");',
        "w = filter_period_intersect(w, a);",
        'RETURN = merge_events_by_keys(w, ["title"]);',
    ]

    def iso(t: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(t))

    body = json.dumps({"timeperiods": [f"{iso(a)}/{iso(b)}" for a, b in periods], "query": query}).encode()
    req = urllib.request.Request(f"{AW_URL}/api/0/query/", body, {"Content-Type": "application/json"})
    answer = json.load(urllib.request.urlopen(req, timeout=60))
    return [
        {e["data"]["title"]: e["duration"] for e in events if e["data"]["title"].startswith("[")} for events in answer
    ]


def eye_time_query(session_name: str, start: float, out_path: str) -> None:
    """Write the session's time per AW day to out_path: the time of its window title, from the day it began.
    Without an answer the file stays as it is, so the last known time stays on screen."""
    now = time.time()
    per_day = eye_days(start, now)
    if per_day is None:
        return
    title = re.compile(aw_title_regex(session_name))
    days = [[day, sum(s for t, s in titles.items() if title.search(t))] for day, titles in per_day.items()]
    with open(out_path, "w") as f:
        json.dump({"name": session_name, "secs": sum(s for _, s in days), "days": days, "today": days[-1][0],
                   "at": now}, f)


def eye_days_suffix(days: list, today: str, max_days: int = 3) -> str:
    """" (1h yesterday, 15m today)" when the eye time spans more than one AW day, else ""."""
    shown = [(d, s) for d, s in days if s >= 60]
    if len(shown) < 2:
        return ""
    ref = date.fromisoformat(today)

    def name(day: str) -> str:
        d = date.fromisoformat(day)
        ago = (ref - d).days
        if ago == 0:
            return "today"
        if ago == 1:
            return "yesterday"
        return d.strftime("%a" if 1 < ago < 7 else "%b %-d")

    parts = [f"{duration(s * 1000)} {name(d)}" for d, s in shown[-max_days:]]
    return " (" + ("…, " if len(shown) > max_days else "") + ", ".join(parts) + ")"


def eye_time(session_id: str, session_name: str, duration_ms: float) -> tuple[float | None, list, str | None]:
    """Cached eye time; kicks off a background refresh when stale. Never blocks on AW."""
    path = os.path.join(CACHE_DIR, f"{session_id}.eye.json")
    cached = {}
    try:
        with open(path) as f:
            cached = json.load(f)
    except Exception:
        pass
    fresh = cached.get("name") == session_name and time.time() - cached.get("at", 0) < EYE_TTL
    if not fresh:
        # touch first so concurrent renders don't spawn duplicate refreshes
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(path, "w") as f:
            kept = cached if cached.get("name") == session_name else {}
            json.dump({**kept, "name": session_name, "at": time.time()}, f)
        start = time.time() - duration_ms / 1000 - 60
        subprocess.Popen(
            [sys.executable, __file__, "--eye", session_name, str(start), path],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    if cached.get("name") != session_name:
        return None, [], None
    return cached.get("secs"), cached.get("days") or [], cached.get("today")


def agent_refs(data: dict) -> str:
    try:
        from agent_refs import refs_option
        cwd = (data.get("workspace") or {}).get("current_dir") or data.get("cwd") or ""
        return refs_option(data.get("session_id") or "", data.get("transcript_path") or "", cwd)
    except Exception:
        return ""


def export_tmux(data: dict) -> None:
    """Publish this session's numbers as tmux options for the vtabs sidebar
    widget: per pane @cc-model/@cc-ctx/@cc-cost/@cc-cache-exp/@agent-refs, server-wide
    @cc-7d/@cc-7d-reset. Calls tmux only when a value changed."""
    pane = os.environ.get("TMUX_PANE")
    if not pane or not os.environ.get("TMUX"):
        return
    ctx = data.get("context_window") or {}
    pc = data.get("prompt_cache") or {}
    seven = ((data.get("rate_limits") or {}).get("seven_day")) or {}
    def whole(v: object) -> str:  # percentages and epochs may arrive as floats
        return str(round(v)) if isinstance(v, (int, float)) else ""

    usd = (data.get("cost") or {}).get("total_cost_usd")
    vals = {
        "@cc-model": (data.get("model") or {}).get("display_name") or "",
        "@cc-ctx": whole(ctx.get("used_percentage")),
        "@cc-cost": f"{usd:.2f}" if isinstance(usd, (int, float)) else "",
        # "" = no cache info yet (as cache_info shows nothing); "0" = cold.
        "@cc-cache-exp": (whole(pc.get("expires_at")) if pc.get("warm") else "0")
        if pc.get("caching_observed") else "",
        # PRs/issues this session touched, for vtabs labels and `vtabs.py find`.
        "@agent-refs": agent_refs(data),
    }
    glob = {"@cc-7d": whole(seven.get("used_percentage")), "@cc-7d-reset": whole(seven.get("resets_at"))}
    glob = {k: v for k, v in glob.items() if v}
    # Pane ids restart at %0 on every server: key on the server (socket, pid) too.
    server = ",".join(os.environ["TMUX"].split(",")[:2])
    tag = hashlib.sha1(server.encode()).hexdigest()[:8]
    path = os.path.join(CACHE_DIR, f"tmux-{tag}-{pane.lstrip('%')}.json")
    try:
        with open(path) as f:
            if json.load(f) == [vals, glob]:
                return
    except Exception:
        pass
    args = []
    for k, v in vals.items():
        args += ["set-option", "-p", "-t", pane, k, v, ";"]
    for k, v in glob.items():
        args += ["set-option", "-g", k, v, ";"]
    try:
        subprocess.run(["tmux", *args[:-1]], capture_output=True, timeout=2)
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(path, "w") as f:
            json.dump([vals, glob], f)
    except Exception:
        pass


def main() -> None:
    if len(sys.argv) == 5 and sys.argv[1] == "--eye":
        eye_time_query(sys.argv[2], float(sys.argv[3]), sys.argv[4])
        return
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except Exception:
        data = {}
    gptme = data.get("gptme") if isinstance(data, dict) else None
    if isinstance(data, dict) and not gptme:
        export_tmux(data)
    try:
        debug = "/tmp/gptme-statusline-input.json" if gptme else "/tmp/claude-statusline-input.json"
        with open(debug, "w") as f:
            f.write(raw)
    except Exception:
        pass

    model = data.get("model", {}).get("display_name", "?")
    effort = (data.get("effort") or {}).get("level")
    m = c(213, model, bold=True)
    if effort:
        m += c(DIM, f"·{effort}")
    if data.get("fast_mode"):
        m += c(226, " ⚡")

    cwd = data.get("workspace", {}).get("current_dir") or data.get("cwd") or os.getcwd()
    home = os.path.expanduser("~")
    short = cwd.replace(home, "~", 1) if cwd.startswith(home) else cwd
    if len(short) > 32:
        short = "…/" + "/".join(short.split("/")[-2:])
    loc = c(39, short)
    git = git_info(cwd)
    if git:
        loc += " " + git

    line1 = [m, loc]

    ctx = data.get("context_window") or {}
    pct = ctx.get("used_percentage")
    if pct is not None:
        size = ctx.get("context_window_size") or 0
        usage = ctx.get("current_usage") or {}
        used = sum(usage.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        s = c(ctx_color(pct), f"{pct:.0f}%", bold=True)
        if size:
            s += c(DIM, f" {tokens(used)}/{tokens(size)}")
        line1.append(s)

    cost = data.get("cost") or {}
    usd = cost.get("total_cost_usd")
    if usd is not None:
        line1.append(c(cost_color(usd), f"${usd:.2f}", bold=True))
    added, removed = cost.get("total_lines_added", 0), cost.get("total_lines_removed", 0)
    if added or removed:
        line1.append(c(78, f"+{added}") + " " + c(203, f"−{removed}"))
    if cost.get("total_duration_ms"):
        dur = c(DIM, "⏱ " + duration(cost["total_duration_ms"]))
        if cost.get("total_api_duration_ms"):
            dur += c(238, f" (api {duration(cost['total_api_duration_ms'])})")
        line1.append(dur)
    if gptme:
        # what the agent is doing (gptme-tui has no other activity indicator)
        state = gptme.get("state", "")
        if state and state != "idle":
            line1.append(c(220, state, bold=True))
        if gptme.get("queued"):
            line1.append(c(DIM, f"⏳ {gptme['queued']} queued"))

    line2 = []
    if data.get("session_name"):
        line2.append(c(252, f"“{data['session_name']}”"))
    if gptme or (data.get("session_id") and data.get("transcript_path")):
        if gptme:
            turns, steps = gptme.get("turns", 0), gptme.get("steps", 0)
            counts = Counter(gptme.get("tools") or {})
        else:
            turns, steps, counts = transcript_stats(data["session_id"], data["transcript_path"])
        stats = []
        if data.get("session_name") and cost.get("total_duration_ms"):
            secs, days, today = eye_time(data["session_id"], data["session_name"], cost["total_duration_ms"])
            if secs:
                stats.append(c(219, f"👁 {duration(secs * 1000)}", bold=True) + c(DIM, eye_days_suffix(days, today) if today else ""))
        if turns:
            stats.append(c(117, f"↻ {turns} turn{'s' if turns != 1 else ''}", bold=True))
        if steps:
            st = c(153, f"⇢ {steps} steps")
            usd = (data.get("cost") or {}).get("total_cost_usd")
            if usd:
                st += c(DIM, f" ${usd / steps:.3f}/step" if usd / steps < 0.1 else f" ${usd / steps:.2f}/step")
            stats.append(st)
        ts = tools_summary(counts)
        if ts:
            stats.append(ts)
        if stats:
            line2.append(c(DIM, " · ").join(stats))
    ci = cache_info(data.get("prompt_cache") or {})
    if ci:
        line2.append(ci)

    print(SEP.join(line1))
    if line2:
        print(SEP.join(line2))


if __name__ == "__main__":
    main()
