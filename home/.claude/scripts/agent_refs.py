#!/usr/bin/env python3
"""GitHub PRs/issues an agent session touched, read from its transcript.

statusline.py calls refs_option() on every render and publishes the result as
the pane option @agent-refs. The vtabs sidebar labels a window with the newest
ref the session acted on, and `vtabs.py SOCKET find REF` jumps to the pane
whose session touched REF (the Raycast script vtabs-find.sh wraps that).

Only the agent's own shell commands count (Claude Code's Bash/Monitor tool
calls, agy's run_command), never text it read or wrote, plus the URL that a
`gh pr create` printed. A ref is "acted" on when the command changed or
watched it: gh pr create/merge/comment/review/checks/..., gh issue
comment/edit/close/..., a writing `gh api repos/O/R/pulls|issues/N...`, or
pr-watch.py. Anything else in a command line that names it (gh pr view, a
URL) only counts as "viewed"; heredoc bodies (PR text, scripts) not at all.

Option value: space-separated `owner/repo#N:a:EPOCH` (a = acted, v = viewed),
newest first, at most MAX_ACTED acted and MAX_VIEWED viewed refs.

Incremental like statusline.transcript_stats: the byte offset and per-ref
state are cached per session, so a render reads only new lines.

    agent_refs.py TRANSCRIPT [CWD]   print the option value for a transcript
"""

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime

CACHE_DIR = os.path.join(os.environ.get("TMPDIR", "/tmp"), "claude-statusline")
CACHE_VERSION = 2  # 2: an acted ref's time is its last action, not its last mention
MAX_ACTED = 8
MAX_VIEWED = 4

NAME = r"[A-Za-z0-9][\w.-]*"
URL = re.compile(rf"github\.com/({NAME})/({NAME})/(?:pull|issues)/(\d+)")
SHORT = re.compile(rf"(?<![\w./-])({NAME})/({NAME})#(\d+)\b")
API = re.compile(rf"\brepos/({NAME})/({NAME})/(?:pulls|issues)/(\d+)")
# gh subcommands that take a PR/issue number, and which of them act on it.
GH_VERBS = {
    "pr": {"view", "diff", "checks", "merge", "comment", "review", "ready", "edit", "close",
           "reopen", "checkout", "lock", "unlock", "update-branch"},
    "issue": {"view", "comment", "edit", "close", "reopen", "lock", "unlock", "pin",
              "unpin", "transfer", "develop"},
}
GH_VIEW = {"view", "diff"}
# Flags that take the next word as their value, so it is not the number.
# Short flags differ per verb (`pr review -a` approves, `pr merge -m` merges,
# `pr close -c` takes a comment); long ones are unambiguous.
LONG_VALUE_FLAGS = {"--body", "--body-file", "--title", "--subject", "--json", "--jq", "--template",
                    "--limit", "--milestone", "--base", "--head", "--author-email", "--interval",
                    "--comment", "--reason", "--match-head-commit", "--add-label", "--remove-label",
                    "--add-assignee", "--remove-assignee", "--add-reviewer", "--remove-reviewer",
                    "--add-project", "--remove-project", "--branch", "--name", "--duplicate-of"}
SHORT_VALUE_FLAGS = {
    "view": {"-q", "-t"}, "diff": set(), "checks": {"-i"}, "comment": {"-b", "-F"},
    "review": {"-b", "-F"}, "merge": {"-b", "-F", "-t", "-A"}, "close": {"-c", "-r"},
    "reopen": {"-c"}, "edit": {"-b", "-F", "-t", "-m", "-B"}, "checkout": {"-b"},
    "develop": {"-b", "-n", "-R"}, "transfer": set(), "ready": set(),
}
DEFAULT_SHORT_VALUE_FLAGS = {"-b", "-F", "-t", "-q"}
API_WRITE = {"-f", "-F", "--field", "--raw-field", "--input"}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n[ \t]*\2[ \t]*(?=\n|$)", re.S)
# Words that run the rest of the line as the command, with their options
# that take a value (timeout also takes a duration).
WRAPPERS = {
    "command": set(), "exec": {"-a"}, "env": {"-u", "-C", "-S", "--unset", "--chdir"},
    "time": set(), "nohup": set(), "sudo": {"-u", "-g", "-h", "-p", "-C", "-U", "-D", "-r", "-t"},
    "nice": {"-n", "--adjustment"}, "timeout": {"-k", "-s", "--kill-after", "--signal"},
}


def segments(code):
    """Split a command line at ;, |, ||, && and newlines outside quotes, so a
    quoted multi-line --body stays inside its command."""
    out, cur, quote, i = [], [], "", 0
    while i < len(code):
        ch = code[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < len(code):
                cur.append(code[i:i + 2])
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch == "\\" and i + 1 < len(code):
            cur.append(code[i:i + 2])
            i += 2
            continue
        elif ch in "'\"":
            quote = ch
        elif ch in ";|\n" or ch == "&" and not (cur and cur[-1] in "<>") and code[i + 1:i + 2] != ">":
            # & also ends a command (in the background), but not in 2>&1 or &>
            out.append("".join(cur))
            cur = []
            i += 2 if code.startswith(("&&", "||"), i) else 1
            continue
        cur.append(ch)
        i += 1
    out.append("".join(cur))
    return out


def split_words(text):
    try:
        return shlex.split(text, comments=False)
    except ValueError:
        return text.split()


def github_repo(cwd, repos):
    """owner/repo a bare `gh pr view N` in `cwd` refers to, like gh picks the
    base repo: the remote `gh repo set-default` marked (gh-resolved = base),
    else "upstream", "github", "origin". Memoized in `repos` (cached state)."""
    if not cwd:
        return ""
    if cwd not in repos:
        found = ""
        try:
            out = subprocess.run(["git", "-C", cwd, "remote", "-v"], capture_output=True,
                                 text=True, timeout=2).stdout
            urls = {}
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    urls.setdefault(parts[0], parts[1])
            marked = subprocess.run(["git", "-C", cwd, "config", "--get-regexp", r"^remote\..*\.gh-resolved$"],
                                    capture_output=True, text=True, timeout=2).stdout
            base = [line.split()[0][len("remote."):-len(".gh-resolved")]
                    for line in marked.splitlines() if line.split()[-1:] == ["base"]]
            for name in (*base, "upstream", "github", "origin", *urls):
                m = re.search(rf"github\.com[:/]({NAME})/({NAME}?)(?:\.git)?/?$", urls.get(name, ""))
                if m:
                    found = f"{m.group(1)}/{m.group(2).removesuffix('.git')}"
                    break
        except Exception:
            pass
        if not found:
            return ""  # not memoized: a remote may be added (or git was slow)
        repos[cwd] = found
    return repos[cwd]


def command_words(words):
    """The words from the executed program on: leading VAR=value assignments
    and wrappers (env, exec, timeout 30, ...) skipped, so that `gh` counts
    only when it runs, not as an argument (`echo gh pr merge 9`)."""
    i = 0
    while i < len(words):
        word = words[i]
        if re.fullmatch(r"[A-Za-z_]\w*=.*", word):
            i += 1
        elif word in WRAPPERS:
            i += 1
            while i < len(words) and words[i].startswith("-") and words[i] != "--":
                i += 2 if words[i] in WRAPPERS[word] else 1
            if i < len(words) and words[i] == "--":
                i += 1
            if word == "timeout":
                i += 1  # the duration
        else:
            break
    return words[i:]


def gh_number_refs(words, cwd, repos):
    """Refs from `gh pr|issue VERB ... N [-R owner/repo]` in one command's words."""
    out = []
    words = command_words(words)
    if not words or os.path.basename(words[0]) != "gh":
        return out
    # -R/--repo may also come before the subcommand (`gh -R o/r pr merge 12`):
    # move it after the verb, where the loop below reads it.
    head, moved = [], []
    k = 1
    while k < len(words) and len(head) < 2:
        if words[k] in ("-R", "--repo") and k + 1 < len(words):
            moved += words[k:k + 2]
            k += 2
        elif words[k].startswith("--repo="):
            moved.append(words[k])
            k += 1
        else:
            head.append(words[k])
            k += 1
    words = [words[0], *head, *moved, *words[k:]]
    for i, word in enumerate(words[:1]):
        if i + 2 >= len(words):
            continue
        kind, verb = words[i + 1], words[i + 2]
        if verb not in GH_VERBS.get(kind, ()):
            continue
        rest = words[i + 3:]
        value_flags = LONG_VALUE_FLAGS | SHORT_VALUE_FLAGS.get(verb, DEFAULT_SHORT_VALUE_FLAGS)
        repo, number = "", ""
        for j, arg in enumerate(rest):
            prev = rest[j - 1] if j else ""
            if arg in ("-R", "--repo") and j + 1 < len(rest):
                repo = rest[j + 1]
            elif arg.startswith("--repo="):
                repo = arg.split("=", 1)[1]
            elif prev in value_flags or number:
                continue
            elif re.fullmatch(r"#?\d+", arg):
                number = arg.lstrip("#")
            elif m := URL.fullmatch(arg.removeprefix("https://").removeprefix("http://").removeprefix("www.")):
                # `gh pr merge https://github.com/o/r/pull/1`: the target itself
                if not repo:
                    repo = f"{m[1]}/{m[2]}"
                number = m[3]
        repo = repo.removeprefix("https://github.com/").removeprefix("github.com/").strip("/")
        if number and not re.fullmatch(rf"{NAME}/{NAME}", repo):
            repo = github_repo(cwd, repos)
        if number and repo:
            out.append((f"{repo}#{number}", verb not in GH_VIEW))
    return out


# gh api options that take a value (the endpoint is the first other word).
API_VALUE_FLAGS = {"-X", "--method", "-f", "--raw-field", "-F", "--field", "-H", "--header",
                   "--input", "-q", "--jq", "-t", "--template", "--hostname", "--preview", "--cache"}


def api_endpoint(args):
    """The endpoint argument of `gh api ARGS`: a ref in a field value
    (-f 'body=see repos/o/r/pulls/9') is payload, not the target."""
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in API_VALUE_FLAGS:
            skip = True
        elif not arg.startswith("-"):
            return arg
    return ""


def runs_pr_create(command):
    """Whether one of the command's segments runs `gh pr create` (not e.g.
    `grep "gh pr create" notes`, whose output would hold unrelated URLs)."""
    for segment in segments(HEREDOC.sub(lambda m: m[0][:m[0].index("\n") + 1], command)):
        run = command_words(split_words(segment))
        if run[:1] and os.path.basename(run[0]) == "gh" and run[1:3] == ["pr", "create"]:
            return True
    return False


def command_refs(command, cwd="", repos=None):
    """[(owner/repo#N, acted)] named by one shell command line."""
    repos = {} if repos is None else repos
    found = []
    # Heredoc bodies (PR/commit text, scripts, test fixtures) name refs in
    # passing; they are not commands on them.
    # Keep the line that opens the heredoc (`cat <<'EOF' | gh pr comment 12
    # --body-file -`): only its body and terminator go.
    code = HEREDOC.sub(lambda m: m[0][:m[0].index("\n") + 1], command)
    here = cwd
    for segment in segments(code):
        words = split_words(segment)
        if len(words) == 2 and words[0] == "cd":
            path = os.path.expanduser(words[1])
            here = path if os.path.isabs(path) else os.path.join(here or "/", path)
            continue
        acted = any(os.path.basename(w) in ("pr-watch.py", "pr-watch") for w in words)
        refs = gh_number_refs(words, here, repos)
        named = [f"{m[1]}/{m[2]}#{m[3]}" for m in URL.finditer(segment)]
        named += [f"{m[1]}/{m[2]}#{m[3]}" for m in SHORT.finditer(segment)]
        run = command_words(words)
        api = []
        if run[:1] and os.path.basename(run[0]) == "gh" and "api" in run[1:2]:
            endpoint = api_endpoint(run[2:])
            if "{owner}" in endpoint or "{repo}" in endpoint:
                # gh fills these from the current directory's repository.
                owner, _, name = github_repo(here, repos).partition("/")
                if owner:
                    endpoint = endpoint.replace("{owner}", owner).replace("{repo}", name)
            api = [f"{m[1]}/{m[2]}#{m[3]}" for m in API.finditer(endpoint)]
        # An explicit method decides; else fields make gh send a POST.
        # Values may be attached (-XGET, -fbody=x, --method=GET).
        method = next((words[k + 1].upper() for k, w in enumerate(words)
                       if w in ("-X", "--method") and k + 1 < len(words)), "")
        method = method or next((w.split("=", 1)[1].upper() for w in words if w.startswith("--method=")), "")
        method = method or next((w[2:].upper() for w in words if w.startswith("-X") and len(w) > 2), "")
        fields = any(w in API_WRITE or w.startswith(("--field=", "--raw-field="))
                     or re.fullmatch(r"-[fF]\S+", w) for w in words)
        api_write = bool(api) and (method != "GET" if method else fields)
        found += refs
        found += [(r, acted) for r in named]
        found += [(r, api_write or acted) for r in api]
    merged = {}  # one entry per ref: acted if any mention acted
    for ref, acted in found:
        merged[ref] = merged.get(ref, False) or acted
    return list(merged.items())


def entry_time(entry):
    stamp = entry.get("timestamp") or entry.get("created_at")
    if isinstance(stamp, str):
        try:
            return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp())
        except ValueError:
            pass
    return int(time.time())


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
    return ""


def unquote(value):
    """agy's tool args are JSON-encoded strings ("\\"ls -la\\"")."""
    if isinstance(value, str) and value.startswith('"'):
        try:
            decoded = json.loads(value)
            if isinstance(decoded, str):
                return decoded
        except ValueError:
            pass
    return value if isinstance(value, str) else ""


def scan_line(entry, state, cwd):
    """Update state["refs"] from one transcript entry (Claude Code or agy)."""
    refs, repos, pending = state["refs"], state["repos"], state["pending"]
    here = entry.get("cwd") or cwd
    when = entry_time(entry)

    def touch(ref, acted):
        # [1, last acted] once acted on (a later view does not make it newer),
        # else [0, last viewed].
        old = refs.get(ref, [0, 0])
        if acted:
            refs[ref] = [1, max(old[1] if old[0] else 0, when)]
        elif not old[0]:
            refs[ref] = [0, max(old[1], when)]

    commands = []
    if entry.get("type") == "assistant" and not entry.get("isSidechain"):
        content = (entry.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else ():
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") in ("Bash", "Monitor"):
                command = (block.get("input") or {}).get("command")
                if isinstance(command, str):
                    commands.append((command, here))
                    if runs_pr_create(command) and block.get("id"):
                        pending[block["id"]] = 1
    elif entry.get("type") == "user":
        content = (entry.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else ():
            if isinstance(block, dict) and block.get("type") == "tool_result" and pending.pop(block.get("tool_use_id"), None):
                if not block.get("is_error"):
                    for m in URL.finditer(text_of(block.get("content"))):
                        if "/pull/" in m[0]:
                            touch(f"{m[1]}/{m[2]}#{m[3]}", True)
    elif entry.get("type") == "PLANNER_RESPONSE":  # agy
        for call in entry.get("tool_calls") or ():
            if isinstance(call, dict) and call.get("name") == "run_command":
                args = call.get("args") or {}
                command = unquote(args.get("CommandLine"))
                if command:
                    commands.append((command, unquote(args.get("Cwd")) or here))
    for command, where in commands:
        for ref, acted in command_refs(command, where, repos):
            touch(ref, acted)


def scan(session_id, transcript, cwd=""):
    """{owner/repo#N: [acted, last epoch]} for a transcript, read incrementally."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    safe = re.sub(r"[^\w.-]", "_", session_id or os.path.basename(transcript))
    cache_path = os.path.join(CACHE_DIR, f"refs-{safe}.json")
    fresh = {"v": CACHE_VERSION, "path": transcript, "offset": 0, "refs": {}, "repos": {}, "pending": {}}
    state = fresh
    try:
        with open(cache_path) as f:
            loaded = json.load(f)
        if loaded.get("v") == CACHE_VERSION and loaded.get("path") == transcript:
            state = loaded
    except Exception:
        pass
    try:
        size = os.path.getsize(transcript)
        if size < state["offset"]:  # rewritten: rescan
            state = dict(fresh, repos=state["repos"])
        if size > state["offset"]:
            with open(transcript, "rb") as f:
                f.seek(state["offset"])
                chunk = f.read()
            end = chunk.rfind(b"\n") + 1
            for line in chunk[:end].splitlines():
                # Cheap prefilter: only lines that can hold a command or a PR URL.
                if b"tool_use" not in line and b"tool_result" not in line and b"run_command" not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    scan_line(entry, state, cwd)
            state["offset"] += end
            tmp = f"{cache_path}.{os.getpid()}"
            with open(tmp, "w") as f:
                json.dump(state, f)
            os.replace(tmp, cache_path)
    except Exception:
        pass
    return state["refs"]


def encode(refs):
    """The @agent-refs value: newest first, acted and viewed capped separately."""
    order = sorted(refs.items(), key=lambda kv: -kv[1][1])
    acted = [(r, v) for r, v in order if v[0]][:MAX_ACTED]
    viewed = [(r, v) for r, v in order if not v[0]][:MAX_VIEWED]
    keep = sorted(acted + viewed, key=lambda kv: -kv[1][1])
    return " ".join(f"{r}:{'a' if v[0] else 'v'}:{v[1]}" for r, v in keep)


def resolve_transcript(transcript):
    """The transcript file a statusline means. agy (1.5) reports paths under
    ~/.gemini/antigravity/ while it writes them under ~/.gemini/antigravity-cli/."""
    if transcript and not os.path.exists(transcript) and "/.gemini/antigravity/" in transcript:
        alt = transcript.replace("/.gemini/antigravity/", "/.gemini/antigravity-cli/", 1)
        if os.path.exists(alt):
            return alt
    return transcript


def refs_option(session_id, transcript, cwd=""):
    if not transcript:
        return ""
    return encode(scan(session_id, resolve_transcript(transcript), cwd))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    path = sys.argv[1]
    key = "cli-" + hashlib.sha1(os.path.abspath(path).encode()).hexdigest()[:16]  # stable across runs
    print(refs_option(key, path, sys.argv[2] if len(sys.argv) > 2 else ""))
