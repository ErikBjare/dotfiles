#!/usr/bin/env python3
"""Which agent session runs in which tmux pane, saved next to every
tmux-resurrect save, and a helper that resumes them after a restore.

resurrect brings agent panes back as shells with their old screen contents
(claude/agy/codex/gptme are deliberately not in @resurrect-processes: relaunching
the saved command line would start new sessions with the first prompt). This
records each pane's session id so they can be resumed instead.

  save      @resurrect-hook-post-save-all: writes agents_<time>_<server pid>.json
            in the resurrect dir and points `last-agents` at it.
  resume    dry run by default: what would be resumed where. --apply sends
            `cd <cwd> && <resume command>` to each pane, one at a time, then
            gives the pane back the state and time of its last turn, for vtabs.

Session ids come from, in order: ~/.claude/sessions/<pid>.json (Claude Code,
live processes only), the pane option @agent-session (set by
~/.claude/scripts/tmux-agent-status.sh from the hook input: Claude/Codex
session_id, agy root conversationId), @agent-title-conv (agy, agy-title.py),
and the agent's own argv (`codex resume <id>`, `agy --resume <id>`).
gptme and gptme-tui keep the .lock file in their conversation's folder open, so
the process itself says which one it runs, also when it was started without a
name. After /fork the lock stays on the original, which is then what's resumed.

A pane whose agent died without exiting (OOM, kill -9) keeps @agent-session,
since only a clean exit's SessionEnd hook clears it, so later saves still list
that session, marked "died", for a day. That needs SessionEnd: Claude Code and
Codex have it; agy and gptme do not, so a dead pane of theirs can't be told from
a closed one and is not carried.

Which save to resume from: by default, within a day of tmux starting, the
newest map saved before this tmux server started (after a crash, reboot or
kill-server, the state the restore came from); otherwise this server's newest
map.
--latest takes this server's newest map (never another server's), for when
the agents died but tmux did not.
--file names one.

Panes are found by pane id when the map comes from this tmux server, and by
session:window.pane after a restore (ids don't survive one; indexes do), and
then only if the pane's directory still matches the save.
"""

import argparse
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
HARNESSES = ("claude", "agy", "codex", "gptme")
# Programs that go by another name than their harness.
PROGRAMS = {**{h: h for h in HARNESSES}, "gptme-tui": "gptme"}
INTERPRETER = re.compile(r"node(\d+)?|bun|deno|tsx|python3?(\.\d+)?")
SHELLS = {"zsh", "fish", "bash", "sh", "-zsh", "-fish", "-bash", "-sh"}
RESTORE_WINDOW = 24 * 3600  # seconds after tmux starts that a restore is resumable
# Harnesses whose SessionEnd hook clears @agent-session on a clean exit.
CLEAN_EXIT_CLEARS = ("claude", "codex")
# Claude's folder trust prompt, by its two answers: the question above them has
# been reworded before (2.1.358: "Trust this folder?"). "❯" marks the selected one.
TRUST_NO = re.compile(r"^\W*❯\s*(\d+\.\s*)?No, exit", re.M)
TRUST_YES = re.compile(r"^\W*❯\s*(\d+\.\s*)?Yes, I trust", re.M)
TRUST_ANY = re.compile(r"Yes, I trust")


def tmux(*args):
    try:
        return subprocess.run(["tmux", *args], capture_output=True, text=True)
    except OSError:  # no tmux at all: nothing to read
        return subprocess.CompletedProcess(["tmux", *args], 127, "", "")


def resurrect_dir():
    d = tmux("show", "-gqv", "@resurrect-dir").stdout.strip()
    return os.path.expanduser(d or "~/.tmux/resurrect")


def server_info():
    out = tmux("display", "-p", "#{pid} #{start_time}").stdout.split()
    return (int(out[0]), int(out[1])) if len(out) == 2 else (0, 0)


PANE_FIELDS = [
    "pane_id", "session_name", "window_index", "pane_index", "pane_pid",
    "pane_current_command", "pane_current_path", "pane_title",
    "@agent-session", "@agent-state", "@agent-title-conv",
    "@agent-state-since", "@agent-ask", "@agent-seen",
]


def list_panes():
    # Tab-separated, as resurrect's own save: tmux escapes control characters
    # such as \x1f in format output (as \037), but passes tabs through.
    fmt = "\t".join("#{%s}" % f for f in PANE_FIELDS)
    out = tmux("list-panes", "-a", "-F", fmt).stdout
    panes = []
    for line in out.splitlines():
        vals = line.split("\t")
        if len(vals) == len(PANE_FIELDS):
            p = dict(zip(PANE_FIELDS, vals))
            p["target"] = f"{p['session_name']}:{p['window_index']}.{p['pane_index']}"
            panes.append(p)
    return panes


def process_table():
    """{pid: (ppid, argv string)} from one ps call."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="],
                         capture_output=True, text=True).stdout
    procs = {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            procs[int(parts[0])] = (int(parts[1]), parts[2] if len(parts) > 2 else "")
    return procs


def claude_sessions(procs):
    """Live interactive Claude Code sessions: {pane_id: [{sessionId, pid, cwd}]}.
    A list: pane ids are per tmux server, so another server's %N can collide.
    Records outlive a crash, and their pid may since belong to something
    else, so the pid must still run claude."""
    by_pane = {}
    for path in glob.glob(os.path.join(HOME, ".claude/sessions/*.json")):
        try:
            with open(path) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        pid, sid, where = d.get("pid"), d.get("sessionId"), d.get("tmux") or ""
        if not (isinstance(pid, int) and sid and "%" in where):
            continue
        if agent_process([pid], procs)[0] != "claude":
            continue
        if d.get("kind") not in (None, "interactive"):
            continue
        by_pane.setdefault("%" + where.rsplit("%", 1)[1], []).append(
            {"sessionId": sid, "pid": pid, "cwd": d.get("cwd")})
    return by_pane


def process_tree(root, children):
    """root and its descendants, breadth first."""
    order, seen, queue = [], set(), [root]
    while queue:
        pid = queue.pop(0)
        if pid not in seen:
            seen.add(pid)
            order.append(pid)
            queue.extend(children.get(pid, ()))
    return order


def agent_process(tree, procs):
    """The first agent process in the pane's tree: (harness, argv)."""
    pid = agent_pid(tree, procs)
    return parse_agent(procs[pid][1]) if pid else (None, [])


def agent_pid(tree, procs):
    return next((p for p in tree if p in procs and parse_agent(procs[p][1])[0]), None)


def parse_agent(argv):
    """(harness, argv from the agent's own name on) of a command line."""
    try:
        words = shlex.split(argv)
    except ValueError:
        words = argv.split()
    if words:
        name = os.path.basename(words[0])
        if name in PROGRAMS:
            return PROGRAMS[name], [name, *words[1:]]
        # Under an interpreter (an npm install: node …/bin/codex), the
        # agent is its script; argv from there on is the agent's.
        if INTERPRETER.fullmatch(name.lower()):
            for i, arg in enumerate(words[1:], 1):
                if not arg.startswith("-"):
                    script = re.sub(r"\.(m?js|cjs|ts)$", "", os.path.basename(arg))
                    if script in PROGRAMS:
                        return PROGRAMS[script], [script, *words[i + 1:]]
                    break
    return None, []


def gptme_logs():
    """Where gptme keeps its conversations, by the rules in its dirs.py."""
    if os.environ.get("GPTME_LOGS_HOME"):
        return os.path.expanduser(os.environ["GPTME_LOGS_HOME"])
    data = os.environ.get("XDG_DATA_HOME", "")
    if not os.path.isabs(data):
        data = os.path.join(HOME, ".local/share")
        if sys.platform == "darwin" and not os.path.exists(os.path.join(data, "gptme")):
            data = os.path.join(HOME, "Library/Application Support")
    return os.path.join(data, "gptme/logs")


def gptme_log(name):
    return os.path.join(gptme_logs(), name, "conversation.jsonl")


def gptme_one_off(name):
    """Was it a non-interactive run (gptme -n)? gptme saves that with the
    conversation; in argv, a -n could just as well come from the prompt."""
    try:
        with open(os.path.join(os.path.dirname(gptme_log(name)), "config.toml")) as f:
            return re.search(r"^interactive = false$", f.read(), re.M) is not None
    except OSError:
        return False


def open_files(pid):
    """Paths a process has open, in the order of their descriptors."""
    if os.path.isdir("/proc/self/fd"):
        paths = []
        try:
            for fd in sorted(os.listdir(f"/proc/{pid}/fd"), key=int):
                try:
                    paths.append(os.readlink(f"/proc/{pid}/fd/{fd}"))
                except OSError:  # closed meanwhile
                    pass
        except OSError:
            pass
        return paths
    lsof = shutil.which("lsof") or "/usr/sbin/lsof"
    try:
        out = subprocess.run([lsof, "-nPw", "-a", "-p", str(pid), "-Fn"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line[1:] for line in out.splitlines() if line.startswith("n")]


def gptme_session(pid, words):
    """The conversation a gptme process has open: (name, source).
    It holds <conversation>/.lock as long as it runs. Subagents run inside the
    same process and hold theirs too, so those only count when nothing else
    does."""
    named = argv_session("gptme", words)
    logs = os.path.realpath(gptme_logs())
    held = []
    for path in open_files(pid):
        folder, base = os.path.split(path)
        if base == ".lock" and os.path.dirname(folder) == logs:
            held.append(os.path.basename(folder))
    held = [n for n in held if not n.startswith("subagent-")] or held
    if held:
        return (named if named in held else held[0]), "gptme-lock"
    return (named, "argv") if named and os.path.exists(gptme_log(named)) else (None, None)


def flag_value(words, *names):
    for i, w in enumerate(words):
        for n in names:
            if w == n and i + 1 < len(words):
                return words[i + 1]
            if w.startswith(n + "="):
                return w.split("=", 1)[1]
    return None


UUIDISH = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def resume_argv(harness, sid, words):
    """The command that resumes `sid`, keeping the flags that matter."""
    if harness == "claude":
        cmd = ["claude"]
        if "--dangerously-skip-permissions" in words:
            cmd.append("--dangerously-skip-permissions")
        model = flag_value(words, "--model")
        if model:
            cmd += ["--model", model]
        return cmd + ["--resume", sid]
    if harness == "codex":
        cmd = ["codex", "resume"]
        model = flag_value(words, "-m", "--model")
        if model:
            cmd += ["-m", model]
        for f in ("--yolo", "--dangerously-bypass-approvals-and-sandbox"):
            if f in words:
                cmd.append(f)
        return cmd + [sid]
    if harness == "agy":
        cmd = ["agy"]
        if "--dangerously-skip-permissions" in words:
            cmd.append("--dangerously-skip-permissions")
        model = flag_value(words, "--model")
        if model:
            cmd += ["--model", model]
        return cmd + ["--resume", sid]
    if harness == "gptme":
        # The model is saved with the conversation, and /model may have changed
        # it since the start, so the one in argv is left out. Only the long
        # --no-confirm counts: a "-y" can come from the prompt, whose quotes
        # ps drops, and gptme saves its own with the conversation.
        tui = words[:1] == ["gptme-tui"]
        cmd = ["gptme-tui"] if tui else ["gptme"]
        cmd += [f for f in ("--no-confirm", "--inline") if tui and f in words]
        return cmd + (["--resume", sid] if tui else ["--resume", "--name", sid])
    return []


def argv_session(harness, words):
    if harness == "codex" and "resume" in words:
        tail = [w for w in words[words.index("resume") + 1:] if UUIDISH.match(w)]
        return tail[0] if tail else None
    if harness == "agy":
        return flag_value(words, "--resume", "--conversation", "-r")
    if harness == "claude":
        return flag_value(words, "--resume", "-r", "--session-id")
    if harness == "gptme":
        # -n names the conversation in the TUI, but means non-interactive in
        # the CLI, where --resume takes no name either.
        tui = words[:1] == ["gptme-tui"]
        return flag_value(words, "--name", *(("-n", "--resume", "-r") if tui else ()))
    return None


def harness_of(sid):
    return next((h for h in HARNESSES if transcript_exists(h, sid)), None)


def died_entry(p, previous, now):
    """Entry for a pane whose agent is gone but never ran SessionEnd, carried
    from the previous map when it had one (it knows the flags), for a day."""
    sid = p["@agent-session"]
    prior = previous.get(sid) or {}
    harness = prior.get("harness") or harness_of(sid)
    if harness not in CLEAN_EXIT_CLEARS:
        return None
    died_at = prior.get("died_at") or now
    if now - died_at > RESTORE_WINDOW:
        # Expired: forget it in the pane too, or the next save would see a
        # fresh death (no prior entry) and carry it again.
        tmux("set-option", "-pu", "-t", p["pane_id"], "@agent-session")
        return None
    return {
        "target": p["target"],
        "pane_id": p["pane_id"],
        "pane_cwd": p["pane_current_path"],
        "harness": harness,
        "session_id": sid,
        "source": "died",
        "state": "died",
        "died_at": died_at,
        "title": prior.get("title") or p["pane_title"],
        "cwd": prior.get("cwd") or p["pane_current_path"],
        "resume": prior.get("resume") or resume_argv(harness, sid, []),
    }


def collect(procs=None, previous=None):
    """Agent panes now. `previous` ({session_id: entry} from the last map)
    lets a pane whose agent died keep its flags and time of death."""
    procs = procs or process_table()
    previous = previous or {}
    now = int(time.time())
    children = {}
    for pid, (ppid, _) in procs.items():
        children.setdefault(ppid, []).append(pid)
    claude = claude_sessions(procs)
    entries = []
    for p in list_panes():
        tree = process_tree(int(p["pane_pid"] or 0), children)
        agent = agent_pid(tree, procs)
        harness, words = agent_process(tree, procs)
        # Only a record whose process runs in this pane: the %N it names may
        # belong to another tmux server. A Claude that gptme started has a
        # record for this pane too, but isn't the pane's own agent.
        records = claude.get(p["pane_id"], ()) if harness == "claude" else ()
        cc = next((c for c in records if c["pid"] in tree), None)
        if harness is None:
            if p["@agent-session"]:
                entry = died_entry(p, previous, now)
                if entry:
                    entries.append(entry)
            continue
        sid, source = None, None
        if cc:
            sid, source = cc["sessionId"], "claude-sessions"
        elif harness == "gptme":
            sid, source = gptme_session(agent, words)
            if p["@agent-session"]:
                # An older agent's, that died in this pane before gptme started.
                # Forget it, or it is carried as died once gptme is gone.
                tmux("set-option", "-pu", "-t", p["pane_id"], "@agent-session")
        elif p["@agent-session"]:
            sid, source = p["@agent-session"], "pane-option"
        elif harness == "agy" and p["@agent-title-conv"]:
            sid, source = p["@agent-title-conv"], "agy-title"
        else:
            sid = argv_session(harness, words)
            source = "argv" if sid else None
        one_off = harness == "gptme" and sid and gptme_one_off(sid)
        entries.append({
            "target": p["target"],
            "pane_id": p["pane_id"],
            "pane_cwd": p["pane_current_path"],
            "harness": harness,
            "session_id": sid,
            "source": source,
            "state": p["@agent-state"],
            "since": p["@agent-state-since"],
            # vtabs' marks on this turn: ended with a question, looked at.
            "ask": p["@agent-ask"],
            "seen": p["@agent-seen"],
            "title": p["pane_title"],
            # Claude files a transcript under the directory it started in.
            "cwd": (cc or {}).get("cwd") or p["pane_current_path"],
            "resume": resume_argv(harness, sid, words) if sid and not one_off else [],
        })
    return entries


KEEP_DAYS, KEEP_MIN = 30, 5  # resurrect's own pruning defaults


def cmd_save(args):
    """Write this server's map. Named by its own time and server pid, not
    after the shared `last` link: another tmux server saving at the same
    moment may have repointed that already."""
    rdir = resurrect_dir()
    pid, start = server_info()
    if not pid:
        return 0
    # This server's own last map (same server, same panes). Not whatever
    # last-agents points at: another live tmux server saves here too.
    prev = {}
    for candidate in sorted(glob.glob(os.path.join(rdir, "agents_*.json")), reverse=True):
        doc = read_map(candidate)
        if doc and server_of(doc) == (pid, start):
            prev = doc
            break
    previous = {e["session_id"]: e for e in prev.get("panes", []) if e.get("session_id")}
    now = time.time()
    doc = {
        "saved_at": int(now),
        "server_pid": pid,
        "server_start": start,
        "panes": collect(previous=previous),
    }
    name = f"agents_{time.strftime('%Y%m%dT%H%M%S', time.localtime(now))}_{pid}.json"
    tmp = os.path.join(rdir, f".{name}.tmp")
    with open(tmp, "w") as f:
        json.dump(doc, f, indent=1)
    os.replace(tmp, os.path.join(rdir, name))
    link_tmp = os.path.join(rdir, f".last-agents.{os.getpid()}.tmp")
    if os.path.lexists(link_tmp):
        os.unlink(link_tmp)
    os.symlink(name, link_tmp)
    os.replace(link_tmp, os.path.join(rdir, "last-agents"))
    # Prune like resurrect does its saves: older than 30 days, keeping 5.
    maps = sorted(glob.glob(os.path.join(rdir, "agents_*.json")))
    for path in maps[:-KEEP_MIN]:
        try:
            if now - os.path.getmtime(path) > KEEP_DAYS * 86400:
                os.unlink(path)
        except OSError:
            pass
    return 0


def load_map(args):
    rdir = resurrect_dir()
    if args.file:
        path = args.file
    else:
        maps = sorted(glob.glob(os.path.join(rdir, "agents_*.json")))
        if not maps:
            sys.exit(f"no agents_*.json in {rdir} yet")
        pid, start = server_info()
        # The restore came from the newest save made before this server
        # started (continuum restores `last`). Not "any other server's": a
        # second live tmux server may have saved since. Only shortly after
        # start, though: weeks later the restored panes hold other work.
        restored = None
        if not args.latest and time.time() - start < RESTORE_WINDOW:
            for c in reversed(maps):
                doc = read_map(c) or {}
                if doc.get("saved_at", start) >= start:
                    continue
                # A server still running was not restored from: its panes are
                # its own (continuum skips the restore when one runs).
                if tmux_server_alive(doc.get("server_pid"), doc.get("server_start")):
                    continue
                restored = c
                break
        # Otherwise this server's own newest map: another live server's
        # panes and sessions are not ours to resume.
        own = next((c for c in reversed(maps) if server_of(read_map(c)) == (pid, start)), None)
        path = restored or own
        if not path:
            # Only other live servers' maps: none of them is ours to resume.
            sys.exit("no map from this tmux server or from one it was restored from; "
                     "pass --file to choose one")
    with open(path) as f:
        return path, json.load(f)


def tmux_server_alive(pid, start):
    """Is the tmux server that started at `start` with `pid` still running?
    By start time too: after a reboot the pid may belong to this server, a
    tmux client or anything else."""
    if not isinstance(pid, int) or pid <= 0 or not isinstance(start, int):
        return False
    out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True,
                         text=True, env=dict(os.environ, LC_ALL="C")).stdout.strip()
    try:
        began = time.mktime(time.strptime(" ".join(out.split()), "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return False
    return abs(began - start) <= 2


def server_of(doc):
    """(pid, start time) of the tmux server that wrote a map."""
    return ((doc or {}).get("server_pid"), (doc or {}).get("server_start"))


def read_map(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def transcript_exists(harness, sid):
    if harness == "gptme":
        return os.path.exists(gptme_log(sid))
    if harness == "claude":
        pattern = os.path.join(HOME, ".claude/projects/*", f"{sid}.jsonl")
    elif harness == "codex":
        pattern = os.path.join(HOME, ".codex/sessions/*/*/*", f"rollout-*-{sid}.jsonl")
    elif harness == "agy":
        pattern = os.path.join(HOME, ".gemini/antigravity-cli/conversations", f"{sid}.db")
    else:
        return False
    return bool(glob.glob(pattern))


def continued_in(sid):
    """The Claude session that `sid` went on in, or `sid` itself. A turn sent to
    the background runs on under a new id with its own transcript, while the
    pane keeps the old one; the old transcript only names it (continued-in).
    Not followed if the conversation also went on in the old transcript."""
    seen = set()
    while sid not in seen:
        seen.add(sid)
        paths = glob.glob(os.path.join(HOME, ".claude/projects/*", f"{sid}.jsonl"))
        target = None
        for path in paths:
            try:
                with open(path, errors="replace") as f:
                    # Cheap test first: transcripts run to many MB.
                    lines = [x for x in f if '"continued-in"' in x or '"message"' in x]
            except OSError:
                return sid
            # Only what follows the last hand-over matters.
            for line in lines[max((i for i, x in enumerate(lines) if '"continued-in"' in x), default=len(lines)):]:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get("type") == "continued-in":
                    target = record.get("continuedInSessionId")
                elif record.get("type") in ("user", "assistant") and not record.get("isSidechain"):
                    target = None
        if not target or not transcript_exists("claude", target):
            return sid
        sid = target
    return sid


def running_now():
    """(session ids running now, targets of panes with an agent in them).
    From the process tree, not pane_current_command: an agent started by a
    wrapper script shows its shell there."""
    procs = process_table()
    current = [e for e in collect(procs) if e["source"] != "died"]
    ids = {e["session_id"] for e in current if e["session_id"]}
    ids |= {c["sessionId"] for recs in claude_sessions(procs).values() for c in recs}
    # Anywhere else, e.g. in another tmux server: agents with the id in argv.
    for pid in procs:
        harness, words = agent_process([pid], procs)
        if harness == "gptme":
            ids.add(gptme_session(pid, words)[0])
        elif harness:
            ids.add(argv_session(harness, words))
    ids |= other_servers_sessions()
    ids.discard(None)
    return ids, {e["pane_id"] for e in current}


def other_servers_sessions():
    """Session ids that panes of the other tmux servers in this socket
    directory record, read-only: a codex/agy started there without an id in
    argv shows only there. A stale value (agy has no SessionEnd) only makes
    a resume skip, which is the safe side."""
    me = tmux("display", "-p", "#{socket_path}").stdout.strip()
    ids = set()
    for sock in glob.glob(os.path.join(os.path.dirname(me) or "/nonexistent", "*")):
        if sock == me:
            continue
        try:
            out = subprocess.run(
                ["tmux", "-S", sock, "list-panes", "-a", "-F", "#{@agent-session}\t#{@agent-title-conv}"],
                capture_output=True, text=True, timeout=2).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        ids.update(v for line in out.splitlines() for v in line.split("\t") if v)
    return ids


def wait_for_load(max_load, quiet):
    """Hold off while the 1-minute load average is above max_load (5 min cap)."""
    waited = 0
    while os.getloadavg()[0] > max_load and waited < 300:
        if not quiet and waited == 0:
            print(f"  load {os.getloadavg()[0]:.1f} > {max_load:g}, waiting...", flush=True)
        time.sleep(5)
        waited += 5


def answer_trust_prompt(target, timeout):
    """Claude asks whether to trust the folder (every time for ~, which it
    never persists), and its default answer exits. These sessions already
    ran in this folder, so answer yes. Watches for up to `timeout` seconds."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(1)
        screen = tmux("capture-pane", "-p", "-t", target).stdout
        if TRUST_NO.search(screen) and TRUST_ANY.search(screen):
            tmux("send-keys", "-t", target, "Down")
            time.sleep(0.3)
            screen = tmux("capture-pane", "-p", "-t", target).stdout
        # Enter only with yes selected: on "No" it would end the session.
        if TRUST_YES.search(screen):
            tmux("send-keys", "-t", target, "Enter")
            return True
    return False


def current_state():
    live, occupied = running_now()
    panes = {}
    for p in list_panes():
        panes[p["pane_id"]] = panes[p["target"]] = p
    return live, occupied, panes


def blocker(e, live, occupied, panes):
    """Why entry `e` can't be resumed into pane e["dest"] now, or None."""
    sid, harness = e.get("session_id"), e.get("harness")
    pane = panes.get(e["dest"])
    if not sid:
        return "no session id recorded"
    if not e.get("resume"):
        return "one-off run"
    if sid in live:
        return "already running"
    if not transcript_exists(harness, sid):
        return "transcript not found"
    if pane is None:
        return "pane gone"
    if pane["pane_id"] in occupied:
        return "pane runs another agent"
    if pane["pane_current_command"] not in SHELLS:
        return f"pane busy ({pane['pane_current_command']})"
    # By position (after a restore), a closed window renumbers the rest
    # (renumber-windows): the directory must still be the saved pane's.
    if e["dest"] == e["target"] and e.get("pane_cwd") and \
            pane["pane_current_path"] != e["pane_cwd"]:
        return f"pane moved? now in {pane['pane_current_path']}"
    return None


def restore_activity(entries, timeout):
    """Give resumed panes back the state and time of their last turn.

    A resumed agent reports "idle" as of now, so vtabs would show every session
    as minutes old and drop its "asks"/"seen" marks. Waits up to `timeout`
    seconds for that report, and leaves a pane alone once it says anything
    else: it has a new turn. A turn the restart cut off (working, blocked) has
    no end to show and stays idle. Returns the entries still not started."""
    todo = {e["dest"]: e for e in entries
            if e.get("state") in ("done", "waiting", "idle", "error") and (e.get("since") or "").isdigit()}
    deadline = time.time() + timeout
    while todo:
        panes = {}
        for p in list_panes():
            panes[p["pane_id"]] = panes[p["target"]] = p
        for dest, e in list(todo.items()):
            p = panes.get(dest)
            if p and not p["@agent-state"]:
                continue  # not started yet
            del todo[dest]
            if not p or p["@agent-state"] != "idle":
                continue
            # Its background work is gone, so a waiting turn is a finished one.
            state = "done" if e["state"] == "waiting" else e["state"]
            # Only while still idle, in one tmux command: a prompt sent
            # meanwhile must not have its "working" overwritten.
            sets = [f"set-option -p -t {p['pane_id']} {k} {v}" for k, v in (
                ("@agent-state-since", e["since"]), ("@agent-state", state),
                ("@agent-ask", e.get("ask")), ("@agent-seen", e.get("seen")),
            ) if (v or "").isalnum()]
            tmux("if-shell", "-F", "-t", p["pane_id"], "#{==:#{@agent-state},idle}", " ; ".join(sets))
        if not todo or time.time() >= deadline:
            break
        time.sleep(1)
    return list(todo.values())


def cmd_resume(args):
    path, doc = load_map(args)
    saved = time.strftime("%Y-%m-%d %H:%M", time.localtime(doc.get("saved_at", 0)))
    print(f"map: {path} (saved {saved}, tmux server pid {doc.get('server_pid')})")
    # Pane ids hold only within one server: after a restore, go by position.
    # (pid, start time): two servers can start within the same second.
    same_server = server_of(doc) == server_info()
    plan, state = [], current_state()
    for e in doc.get("panes", []):
        if args.only and e.get("harness") not in args.only:
            continue
        e["dest"] = e["pane_id"] if same_server and e.get("pane_id") else e["target"]
        if e.get("harness") == "claude" and e.get("session_id") and e.get("resume"):
            now_in = continued_in(e["session_id"])
            e["resume"] = [now_in if w == e["session_id"] else w for w in e["resume"]]
            e["session_id"] = now_in
        plan.append((e, blocker(e, *state)))
    todo = [e for e, why in plan if why is None]
    for e, why in plan:
        mark = "resume" if why is None else f"skip: {why}"
        # gptme names start with the date: show what tells them apart.
        sid = re.sub(r"^\d{4}-\d\d-\d\d-", "", e.get("session_id") or "-")[:8]
        print(f"{e['target']:<16} {e['harness']:<6} {sid:<8} {e.get('state') or '-':<8} "
              f"{(e.get('title') or '')[:44]:<44} {mark}")
    print(f"{len(todo)} to resume, {len(plan) - len(todo)} skipped")
    if not args.apply:
        if todo:
            print(f"dry run; --apply resumes them {args.stagger:g}s apart")
        return 0
    # One at a time, `--stagger` seconds apart (the trust-prompt watch counts
    # toward it), and not while the machine is already loaded: dozens of
    # agents starting at once is how a restore turns into the next crash.
    resumed = []
    for i, e in enumerate(todo):
        wait_for_load(args.max_load, quiet=False)
        started = time.time()
        # Minutes may have passed since the plan: check the pane again.
        why = blocker(e, *current_state())
        if why:
            print(f"[{i + 1}/{len(todo)}] {e['target']}: skip: {why}", flush=True)
            continue
        line = f"cd {shlex.quote(e['cwd'])} && {shlex.join(e['resume'])}"
        print(f"[{i + 1}/{len(todo)}] {e['target']}: {shlex.join(e['resume'])}", flush=True)
        # An agent killed under a live tmux left its last state in the pane.
        # Clear it, so that restore_activity sees when the resumed one reports.
        for option in ("state", "state-since", "ask", "seen"):
            tmux("set-option", "-pu", "-t", e["dest"], f"@agent-{option}")
        tmux("send-keys", "-t", e["dest"], "-l", line)
        tmux("send-keys", "-t", e["dest"], "Enter")
        resumed.append(e)
        if e["harness"] == "claude" and answer_trust_prompt(e["dest"], max(args.stagger, 10)):
            print("  answered the folder trust prompt (yes)", flush=True)
        if i + 1 < len(todo):
            time.sleep(max(0.0, args.stagger - (time.time() - started)))
        # The ones that are up by now; the slow ones get their time at the end.
        resumed = restore_activity(resumed, 0)
    restore_activity(resumed, 60)
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("save", help="write the pane -> session map for the current save")
    r = sub.add_parser("resume", help="resume agent sessions into their restored panes")
    r.add_argument("--apply", action="store_true", help="send the resume commands (default: dry run)")
    r.add_argument("--latest", action="store_true",
                   help="use this tmux server's newest map (agents died, tmux did not)")
    r.add_argument("--file", help="use this agents_*.json")
    r.add_argument("--only", nargs="+", choices=HARNESSES, help="only these harnesses")
    r.add_argument("--stagger", type=float, default=20, help="seconds between resumes (default 20)")
    r.add_argument("--max-load", type=float, default=float(os.cpu_count() or 8),
                   help="wait while the 1-min load average is above this (default: cores)")
    args = ap.parse_args()
    if args.cmd == "save":
        try:
            return cmd_save(args)
        except Exception as exc:  # never fail a resurrect save over this
            print(f"agent-sessions save: {exc}", file=sys.stderr)
            return 0
    return cmd_resume(args)


if __name__ == "__main__":
    sys.exit(main())
