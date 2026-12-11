"""PR/issue refs from agent transcripts (home/.claude/scripts/agent_refs.py)."""

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "home/.claude/scripts/agent_refs.py"
spec = importlib.util.spec_from_file_location("agent_refs", SCRIPT)
agent_refs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent_refs)


def refs(command, cwd="", repos=None):
    return sorted(set(agent_refs.command_refs(command, cwd, {} if repos is None else repos)))


class CommandRefsTests(unittest.TestCase):
    def test_gh_verbs_act_or_view(self):
        repos = {"/w": "acme/app"}
        self.assertEqual(refs("gh pr merge 12 --squash", "/w", repos), [("acme/app#12", True)])
        self.assertEqual(refs("gh pr view 12 --comments", "/w", repos), [("acme/app#12", False)])
        self.assertEqual(refs("gh pr diff 7 | head", "/w", repos), [("acme/app#7", False)])
        self.assertEqual(refs("gh pr checks 3 --watch", "/w", repos), [("acme/app#3", True)])
        self.assertEqual(refs("gh issue comment 5 --body-file - -R o/r", "/w", repos), [("o/r#5", True)])
        self.assertEqual(refs("gh pr view --repo=o/r 9", "/w", repos), [("o/r#9", False)])
        # -R before the subcommand.
        for cmd in ("gh -R o/r pr merge 12", "gh pr -R o/r merge 12", "gh --repo=o/r pr merge 12"):
            self.assertEqual(refs(cmd, "/w", repos), [("o/r#12", True)], cmd)
        # Flag values are not the number; listing commands name nothing.
        self.assertEqual(refs("gh pr comment --body 4 8", "/w", repos), [("acme/app#8", True)])
        self.assertEqual(refs("gh pr list --limit 30", "/w", repos), [])
        # ...per verb: boolean short flags before the number do not swallow it.
        for cmd in ("gh pr review -a 12", "gh pr review -c 12 -b ok", "gh pr merge -m 12",
                    "gh pr merge -s -d 12", "gh pr close -c bye 12", "gh pr edit -m v1 12"):
            self.assertEqual(refs(cmd + " -R o/r", "/w", repos), [("o/r#12", True)], cmd)
        self.assertEqual(refs("gh pr view -c 12 -R o/r", "/w", repos), [("o/r#12", False)])
        # No repo to resolve: nothing rather than a guess.
        self.assertEqual(refs("gh pr view 12", "/nowhere", {"/nowhere": ""}), [])

    def test_each_segment_is_classified_on_its_own(self):
        got = refs("gh pr view 1 -R o/r && gh pr merge 2 -R o/r; cd /x && gh pr view 3", "", {"/x": "x/y"})
        self.assertEqual(got, [("o/r#1", False), ("o/r#2", True), ("x/y#3", False)])

    def test_urls_short_refs_watchers_and_api(self):
        self.assertEqual(refs("open https://github.com/o/r/pull/4/files"), [("o/r#4", False)])
        self.assertEqual(refs("gh pr merge https://github.com/o/r/pull/4"), [("o/r#4", True)])
        self.assertEqual(refs("gh pr view https://github.com/o/r/pull/4 --comments"), [("o/r#4", False)])
        # Only the command's own target is acted on, not refs its text mentions.
        self.assertEqual(refs('gh pr comment 5 -R o/r --body "superseded by o/r#9, see https://github.com/o/r/pull/8"'),
                         [("o/r#5", True), ("o/r#8", False), ("o/r#9", False)])
        self.assertEqual(refs("~/x/scripts/pr-watch.py o/r#5 o/s#6"), [("o/r#5", True), ("o/s#6", True)])
        self.assertEqual(refs("gh api repos/o/r/pulls/7/comments"), [("o/r#7", False)])
        self.assertEqual(refs("gh api repos/o/r/pulls/7/comments/1/replies -f body=x"), [("o/r#7", True)])
        self.assertEqual(refs("gh api -X PUT repos/o/r/pulls/7/merge-async"), [("o/r#7", True)])
        self.assertEqual(refs("gh api --method GET repos/o/r/issues/8"), [("o/r#8", False)])
        # Attached option values.
        self.assertEqual(refs("gh api repos/o/r/issues/7/comments -fbody=hi"), [("o/r#7", True)])
        self.assertEqual(refs("gh api -XGET repos/o/r/issues/7/comments -f per_page=100"), [("o/r#7", False)])
        # Only the endpoint argument names the target, not field values.
        self.assertEqual(refs("gh api repos/o/r/issues/7/comments -f 'body=See repos/o/r/pulls/99'"), [("o/r#7", True)])
        self.assertEqual(refs("gh api -H 'Accept: x' --method POST repos/o/r/pulls/5/reviews --input r.json"),
                         [("o/r#5", True)])
        # {owner}/{repo} are the current directory's repository; unresolved: nothing.
        repos = {"/w": "acme/app", "/x": ""}
        self.assertEqual(refs("gh api repos/{owner}/{repo}/issues/7/comments -f body=hi", "/w", repos),
                         [("acme/app#7", True)])
        self.assertEqual(refs("gh api repos/{owner}/{repo}/pulls/7", "/x", {"/x": ""}), [])
        self.assertEqual(refs("gh api --method GET repos/o/r/pulls/7/comments -f per_page=100"), [("o/r#7", False)])
        self.assertEqual(refs("gh api -X POST repos/o/r/issues/8/comments --input c.json"), [("o/r#8", True)])
        # Paths are not refs.
        self.assertEqual(refs("cat a/b#1x ./c/d#2"), [])

    def test_quoted_newlines_and_separators_stay_in_their_command(self):
        cmd = 'gh pr comment 12 -R o/r --body "Example:\ngh pr merge 99 -R o/r; x && y\nlater"'
        self.assertEqual(refs(cmd), [("o/r#12", True)])
        # -R after a multi-line body still names the repo (not the cwd's).
        self.assertEqual(refs('gh pr comment 5 --body "Fixed.\n\nThanks" -R o/r', "/w", {"/w": "x/wrong"}),
                         [("o/r#5", True)])
        cmd = "gh pr comment 12 -R o/r --body 'a | gh pr merge 98 -R o/r' && gh pr view 3 -R o/r"
        self.assertEqual(refs(cmd), [("o/r#12", True), ("o/r#3", False)])
        self.assertEqual(agent_refs.segments('a "b\\" ; c" && d \\; e | f'), ['a "b\\" ; c" ', " d \\; e ", " f"])

    def test_gh_counts_only_where_it_runs(self):
        self.assertEqual(refs("echo gh pr merge 99 -R o/r"), [])
        self.assertEqual(refs("echo gh api -X PUT repos/o/r/pulls/7/merge"), [])
        for prefix in ("GH_PAGER= ", "env GH_TOKEN=x ", "timeout 30 ", "command ", "/opt/homebrew/bin/",
                       "nice -n 10 ", "sudo -u bob ", "env -u VAR ", "timeout -k 5 60 ", "timeout --signal=KILL 9 "):
            self.assertEqual(refs(prefix + "gh pr merge 9 -R o/r"), [("o/r#9", True)], prefix)

    def test_cd_with_quoted_paths(self):
        repos = {"/work/my repo": "acme/app", "/w": "x/wrong"}
        self.assertEqual(refs("cd '/work/my repo' && gh pr merge 12", "/w", repos), [("acme/app#12", True)])
        self.assertEqual(refs('cd /work/my\\ repo; gh pr merge 12', "/w", repos), [("acme/app#12", True)])

    def test_background_ampersand_ends_a_command(self):
        self.assertEqual(refs("gh pr view 3 -R o/r & gh pr merge 4 -R o/r"), [("o/r#3", False), ("o/r#4", True)])
        self.assertEqual(refs("sleep 5 & gh pr merge 4 -R o/r"), [("o/r#4", True)])
        self.assertEqual(refs("gh pr merge 4 -R o/r 2>&1 | tail"), [("o/r#4", True)])
        self.assertEqual(refs("gh pr merge 4 -R o/r &>/dev/null"), [("o/r#4", True)])

    def test_heredoc_bodies_do_not_count(self):
        cmd = "gh pr comment 3 -R o/r --body-file - <<'EOF'\nsee o/r#9 and gh pr merge 10\nEOF\n"
        self.assertEqual(refs(cmd), [("o/r#3", True)])
        self.assertEqual(refs("python3 - <<'PY'\nprint('https://github.com/o/r/pull/1')\nPY"), [])
        # The line that opens the heredoc is still a command.
        self.assertEqual(refs("cat <<'EOF' | gh pr comment 12 -R o/r --body-file -\nLGTM o/r#9\nEOF"),
                         [("o/r#12", True)])
        self.assertEqual(refs("python3 - <<'PY' && gh pr merge 13 -R o/r\nx = 1\nPY\ngh pr view 14 -R o/r"),
                         [("o/r#13", True), ("o/r#14", False)])

    def test_repo_from_git_remotes_prefers_the_gh_base(self):
        with tempfile.TemporaryDirectory() as d:
            run = lambda *a: subprocess.run(["git", "-C", d, *a], check=True, capture_output=True)  # noqa: E731
            run("init", "-q")
            run("remote", "add", "origin", "git@github.com:me/app.git")
            self.assertEqual(agent_refs.github_repo(d, {}), "me/app")
            run("remote", "add", "upstream", "https://github.com/acme/app")
            self.assertEqual(agent_refs.github_repo(d, {}), "acme/app")
            run("remote", "add", "zz", "https://github.com/other/app.git")
            run("config", "remote.zz.gh-resolved", "base")
            self.assertEqual(agent_refs.github_repo(d, {}), "other/app")
        self.assertEqual(agent_refs.github_repo("/does/not/exist", {}), "")


class TranscriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch.object(agent_refs, "CACHE_DIR", os.path.join(self.tmp.name, "cache")).start()
        self.addCleanup(patch.stopall)
        self.path = os.path.join(self.tmp.name, "t.jsonl")
        open(self.path, "w").close()

    def write(self, *entries):
        with open(self.path, "a") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

    def bash(self, command, ts, tool_id="t1", name="Bash"):
        return {"type": "assistant", "timestamp": ts, "cwd": "/w",
                "message": {"content": [{"type": "tool_use", "id": tool_id, "name": name,
                                         "input": {"command": command}}]}}

    def test_claude_code_incremental_and_pr_create(self):
        self.write(self.bash("gh pr view 1 -R o/r", "2026-01-01T00:00:00Z"))
        self.assertEqual(agent_refs.refs_option("s", self.path), "o/r#1:v:1767225600")
        self.write(
            self.bash("gh pr create --fill", "2026-01-01T00:01:00Z", "t2"),
            {"type": "user", "timestamp": "2026-01-01T00:01:05Z",
             "message": {"content": [{"type": "tool_result", "tool_use_id": "t2",
                                      "content": "https://github.com/o/r/pull/2\n"}]}},
            self.bash("pr-watch.py o/r#1", "2026-01-01T00:02:00Z", "t3", name="Monitor"),
            # Text the agent read or wrote is not a command.
            {"type": "user", "message": {"content": "look at o/r#99"}},
        )
        self.assertEqual(agent_refs.refs_option("s", self.path), "o/r#1:a:1767225720 o/r#2:a:1767225665")
        # Output of a command that only mentions gh pr create is not a creation.
        self.write(
            self.bash("grep -rn 'gh pr create' notes/", "2026-01-01T00:02:30Z", "t4"),
            {"type": "user", "timestamp": "2026-01-01T00:02:31Z",
             "message": {"content": [{"type": "tool_result", "tool_use_id": "t4",
                                      "content": "notes/a.md: https://github.com/o/r/pull/77\n"}]}},
        )
        self.assertNotIn("#77", agent_refs.refs_option("s", self.path))
        self.assertTrue(agent_refs.runs_pr_create("cd /x && GH_PROMPT_DISABLED=1 gh pr create --fill"))
        self.assertFalse(agent_refs.runs_pr_create("echo gh pr create"))
        # A sidechain (subagent) entry is not this session's work.
        self.write(dict(self.bash("gh pr merge 5 -R o/r", "2026-01-01T00:03:00Z"), isSidechain=True))
        self.assertNotIn("#5", agent_refs.refs_option("s", self.path))

    def test_acted_time_is_the_last_action_not_the_last_mention(self):
        self.write(
            self.bash("gh pr merge 5 -R o/r", "2026-01-01T00:00:00Z", "t1"),
            self.bash("gh pr comment 7 -R o/r", "2026-01-01T00:01:00Z", "t2"),
            self.bash("gh pr view 5 -R o/r", "2026-01-01T00:02:00Z", "t3"),
            self.bash("gh pr view 8 -R o/r", "2026-01-01T00:03:00Z", "t4"),
        )
        self.assertEqual(agent_refs.refs_option("s", self.path),
                         "o/r#8:v:1767225780 o/r#7:a:1767225660 o/r#5:a:1767225600")

    def test_unresolved_repo_is_retried(self):
        with tempfile.TemporaryDirectory() as d:
            repos = {}
            subprocess.run(["git", "-C", d, "init", "-q"], check=True)
            self.assertEqual(refs("gh pr merge 3", d, repos), [])
            subprocess.run(["git", "-C", d, "remote", "add", "origin", "https://github.com/o/r"], check=True)
            self.assertEqual(refs("gh pr merge 3", d, repos), [("o/r#3", True)])

    def test_cli_cache_name_is_stable(self):
        env = {**os.environ, "TMPDIR": self.tmp.name + "/"}
        self.write(self.bash("gh pr merge 4 -R o/r", "2026-01-01T00:00:00Z"))
        for _ in range(2):
            subprocess.run(["python3", str(SCRIPT), self.path], env=env, check=True, capture_output=True)
        cache = Path(self.tmp.name, "claude-statusline")
        self.assertEqual(len([f for f in os.listdir(cache) if f.startswith("refs-cli-")]), 1)

    def test_agy_run_command(self):
        self.write({"type": "PLANNER_RESPONSE", "created_at": "2026-01-01T00:00:00Z",
                    "tool_calls": [{"name": "run_command",
                                    "args": {"CommandLine": json.dumps("gh pr merge 4 -R o/r")}}]})
        self.assertEqual(agent_refs.refs_option("a", self.path), "o/r#4:a:1767225600")

    def test_agy_reported_transcript_path_is_resolved(self):
        home = Path(self.tmp.name)
        real = home / ".gemini/antigravity-cli/brain/c1/.system_generated/logs/transcript.jsonl"
        real.parent.mkdir(parents=True)
        real.write_text(json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-01-01T00:00:00Z",
                                    "tool_calls": [{"name": "run_command",
                                                    "args": {"CommandLine": json.dumps("gh pr merge 4 -R o/r")}}]}) + "\n")
        reported = str(real).replace("/.gemini/antigravity-cli/", "/.gemini/antigravity/")
        self.assertEqual(agent_refs.resolve_transcript(reported), str(real))
        self.assertEqual(agent_refs.refs_option("c1", reported), "o/r#4:a:1767225600")
        # Anything else is left alone, existing or not.
        self.assertEqual(agent_refs.resolve_transcript(self.path), self.path)
        self.assertEqual(agent_refs.resolve_transcript("/nope/t.jsonl"), "/nope/t.jsonl")

    def test_encode_caps_viewed_and_acted_separately(self):
        many = {f"o/r#{i}": [i % 2, 1000 + i] for i in range(30)}
        tokens = agent_refs.encode(many).split()
        self.assertEqual(sum(t.split(":")[1] == "a" for t in tokens), agent_refs.MAX_ACTED)
        self.assertEqual(sum(t.split(":")[1] == "v" for t in tokens), agent_refs.MAX_VIEWED)
        self.assertEqual(tokens[0], "o/r#29:a:1029")  # newest first


if __name__ == "__main__":
    unittest.main()
