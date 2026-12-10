"""Run with python3 -m unittest discover -s tests. No live tmux affected."""

import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / "home/.tmux/agent-status.py"
spec = importlib.util.spec_from_file_location("agent_status", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ParserTests(unittest.TestCase):
    def test_split_reads_and_both_terminators(self):
        states = []
        parser = module.Parser(states.append)
        data = b"noise\x1b]7501;state=working:app=gptme\x1b\\\x1b]7501;state=blocked:kind=permission\x07"
        for byte in data:
            parser.feed(bytes([byte]))
        self.assertEqual(states, ["working", "blocked"])

    def test_ignore_children_queries_and_invalid(self):
        states = []
        parser = module.Parser(states.append)
        parser.feed(
            b"\x1b]7501;?\x07\x1b]7501;state=wat\x07\x1b]7501;state=blocked:id=child\x07"
        )
        parser.feed(b"\x1b]7501;state=done:msg=YQ==\x07")
        self.assertEqual(states, ["done"])

    def test_bounded_and_recovers(self):
        states = []
        parser = module.Parser(states.append)
        parser.feed(b"\x1b]" + b"x" * 10000)
        parser.feed(b"\x1b]7501;state=idle\x07")
        self.assertEqual(states, ["idle"])

    def test_shell_prompt_clears_crashed_agent(self):
        states = []
        parser = module.Parser(states.append)
        parser.feed(b"\x1b]7501;state=working\x07\x1b]133;A\x1b\\")
        self.assertEqual(states, ["working", "clear"])


class InstallTests(unittest.TestCase):
    def test_existing_pipes_are_not_toggled(self):
        calls = []

        def run(*args):
            calls.append(args)
            return SimpleNamespace(returncode=0, stdout="%1:1\n%2:0\n", stderr="")

        with patch.object(module, "tmux", run):
            module.install()
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            calls[1][:5], ("if-shell", "-F", "-t", "%2", "#{==:#{pane_pipe},0}")
        )
        self.assertIn("--watch %%2", calls[1][-1])
        # Shell-escaped by tmux, never interpolated inside shell quotes.
        self.assertIn(" #{q:socket_path}'", calls[1][-1])
        self.assertNotIn('"#{socket_path}"', calls[1][-1])

    def test_vtabs_sidebars_are_skipped(self):
        calls = []

        def run(*args):
            calls.append(args)
            return SimpleNamespace(
                returncode=0,
                stdout=(
                    "%1:0:1:fish\n"
                    "%2:0::exec python3 /h/.tmux/vtabs.py /s render\n"
                    '%3:0::"exec /c/vtabs-pane-abc /h/.tmux/vtabs.py /s /c/h.sock /c/e.log py"\n'
                    "%4:0::fish\n"
                ),
                stderr="",
            )

        with patch.object(module, "tmux", run):
            module.install()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][3], "%4")

    def test_conf_hooks_shell_escape_socket(self):
        conf = (PATH.parent / "agent-status.conf").read_text()
        installs = [line for line in conf.splitlines() if "--install" in line]
        self.assertEqual(len(installs), 4)
        for line in installs:
            self.assertIn("--install #{q:socket_path}", line)


class ReporterTests(unittest.TestCase):
    def run_reports(self, states):
        calls = []
        with patch.object(module, "tmux", lambda *args: calls.append(args)), patch.object(
            module.time, "time", lambda: 1000
        ):
            report = module.reporter("%3")
            for state in states:
                report(state)
        return [c for c in calls if c[0] == "set-option"]

    def test_repeat_report_reapplied_after_manual_clear(self):
        # README: `tmux set-option -pu -t %PANE @agent-state` happens between
        # these reports, outside the watcher; the repeat must not be dropped.
        sets = self.run_reports(["working", "working"])
        tagged = (*module.set_state("%3", "working", 1000), ";",
                  "set-option", "-p", "-t", "%3", "@agent-harness", "gptme")  # fmt: skip
        self.assertEqual(sets, [tagged] * 2)

    def test_repeated_prompt_clears_are_collapsed(self):
        sets = self.run_reports(["clear", "clear", "done", "clear", "clear"])
        unset = (
            "set-option", "-pu", "-t", "%3", "@agent-state", ";",
            "set-option", "-pu", "-t", "%3", "@agent-state-since", ";",
            "set-option", "-pu", "-t", "%3", "@agent-harness",
        )  # fmt: skip
        done = (*module.set_state("%3", "done", 1000), ";",
                "set-option", "-p", "-t", "%3", "@agent-harness", "gptme")  # fmt: skip
        self.assertEqual(sets, [unset, done, unset])


@unittest.skipUnless(shutil.which("tmux"), "tmux not installed")
class SinceTests(unittest.TestCase):
    """@agent-state-since marks the last change, through a real tmux server,
    for both writers: agent-status.py and the Claude Code hook script."""

    HOOK = PATH.parents[1] / ".claude/scripts/tmux-agent-status.sh"

    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.sock = os.path.join(tmp, "s")
        self.tmux("new-session", "-d", "sleep 600")
        self.addCleanup(self.tmux, "kill-server")
        self.pane = self.tmux("display", "-p", "#{pane_id}")

    def tmux(self, *args):
        return subprocess.run(
            ["tmux", "-S", self.sock, *args], capture_output=True, text=True
        ).stdout.strip()

    def read(self):
        return self.tmux("display", "-p", "-t", self.pane, "#{@agent-state} #{@agent-state-since}")

    def test_python_writer(self):
        for state, now, expect in [
            ("working", 100, "working 100"),
            ("working", 200, "working 100"),  # repeat keeps the start
            ("done", 300, "done 300"),
        ]:
            self.tmux(*module.set_state(self.pane, state, now))
            self.assertEqual(self.read(), expect)
        # Upgraded pane: state set before since existed gets stamped.
        self.tmux("set-option", "-pu", "-t", self.pane, "@agent-state-since")
        self.tmux(*module.set_state(self.pane, "done", 400))
        self.assertEqual(self.read(), "done 400")

    def test_hook_script(self):
        env = {**os.environ, "TMUX": f"{self.sock},1,0", "TMUX_PANE": self.pane}

        def hook(state):
            subprocess.run(["sh", str(self.HOOK), state], env=env, input="", check=True)
            return self.read().split(" ")

        state, since = hook("working")
        self.assertEqual(state, "working")
        self.assertTrue(since.isdigit())
        self.tmux("set-option", "-p", "-t", self.pane, "@agent-state-since", "5")
        self.assertEqual(hook("working"), ["working", "5"])
        self.assertNotEqual(hook("done"), ["done", "5"])
        self.assertEqual(hook("clear"), [""])

    def test_waiting_turns_into_done_after_the_timer(self):
        vtabs = PATH.with_name("vtabs.py")
        env = {**os.environ, "TMUX": f"{self.sock},1,0", "TMUX_PANE": self.pane, "VTABS": str(vtabs)}
        self.tmux("set-option", "-g", "@vtabs-waiting-max", "1")  # the shared setting

        def hook(state):
            subprocess.run(["sh", str(self.HOOK), state], env=env, input="", check=True)

        # Stop with a background task: fake it by reporting waiting directly.
        hook("waiting")
        since = self.read().split(" ")[1]
        deadline = time.time() + 8
        while self.read().split(" ")[0] != "done" and time.time() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.read(), f"done {since}")  # age still counts from Stop
        # A newer turn in between: the old timer leaves it alone.
        hook("waiting")
        hook("working")
        time.sleep(3)
        self.assertEqual(self.read().split(" ")[0], "working")

    def test_statusline_exports_whole_numbers(self):
        script = PATH.parents[1] / ".claude/scripts/statusline.py"
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        data = {
            "model": {"display_name": "Opus"}, "context_window": {"used_percentage": 26.6},
            "cost": {"total_cost_usd": 7.4584},
            "prompt_cache": {"warm": True, "caching_observed": True, "expires_at": 1796167832.25},
            "rate_limits": {"seven_day": {"used_percentage": 65.4, "resets_at": 1796371200}},
        }  # fmt: skip
        env = {**os.environ, "TMUX": f"{self.sock},1,0", "TMUX_PANE": self.pane, "TMPDIR": tmp + "/"}
        subprocess.run(["python3", str(script)], input=json.dumps(data), env=env,
                       capture_output=True, text=True, check=True)  # fmt: skip
        got = self.tmux("display", "-p", "-t", self.pane,
                        "#{@cc-ctx} #{@cc-cost} #{@cc-cache-exp} #{@cc-7d} #{@cc-7d-reset}")  # fmt: skip
        self.assertEqual(got, "27 7.46 1796167832 65 1796371200")
        # No cache info yet: empty, not "0" (which the widget shows as cold).
        data["prompt_cache"] = {}
        data["cost"]["total_cost_usd"] = 8.0  # a change, so the export runs again
        subprocess.run(["python3", str(script)], input=json.dumps(data), env=env,
                       capture_output=True, text=True, check=True)  # fmt: skip
        self.assertEqual(self.tmux("display", "-p", "-t", self.pane, "#{@cc-cache-exp}"), "")
        # SessionEnd clears them, so a shell left in the pane shows no Claude line.
        subprocess.run(["sh", str(self.HOOK), "clear"], env=env, input="", check=True)
        self.assertEqual(self.tmux("display", "-p", "-t", self.pane, "#{@cc-model}#{@cc-ctx}"), "")
        # A new session in the same pane with the same values exports again.
        subprocess.run(["python3", str(script)], input=json.dumps(data), env=env,
                       capture_output=True, text=True, check=True)  # fmt: skip
        self.assertEqual(self.tmux("display", "-p", "-t", self.pane, "#{@cc-model}"), "Opus")

    def test_session_start_drops_refs_a_killed_session_left(self):
        # A Claude Code session exported refs, then died without SessionEnd.
        script = PATH.parents[1] / ".claude/scripts/statusline.py"
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        transcript = Path(tmp, "t.jsonl")
        transcript.write_text(json.dumps({
            "type": "assistant", "timestamp": "2026-01-01T00:00:00Z",
            "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash",
                                     "input": {"command": "gh pr merge 9 -R o/old"}}]},
        }) + "\n")  # fmt: skip
        data = {"session_id": "s1", "transcript_path": str(transcript), "model": {"display_name": "Opus"}}
        env = {**os.environ, "TMUX": f"{self.sock},1,0", "TMUX_PANE": self.pane, "TMPDIR": tmp + "/"}
        statusline = lambda: subprocess.run(["python3", str(script)], input=json.dumps(data), env=env,  # noqa: E731
                                            capture_output=True, text=True, check=True)
        refs = lambda: self.tmux("display", "-p", "-t", self.pane, "#{@agent-refs}")  # noqa: E731
        statusline()
        self.assertEqual(refs(), "o/old#9:a:1767225600")
        # The next session's SessionStart (any agent, e.g. agy with no
        # statusline) drops them...
        subprocess.run(["sh", str(self.HOOK), "idle"], env=env, input="", check=True)
        self.assertEqual(refs(), "")
        self.assertEqual(self.read().split(" ")[0], "idle")
        # ...and a resumed Claude Code session re-exports its own, unchanged values.
        statusline()
        self.assertEqual(refs(), "o/old#9:a:1767225600")

    @unittest.skipUnless(shutil.which("lsof"), "lsof not installed")
    def test_stop_with_background_work_is_waiting(self):
        # A run_in_background shell holds its task output file open; Claude
        # resumes by itself when it ends, so the turn is not handed back yet.
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        tasks = Path(tmp, f"claude-{os.getuid()}", "-proj", "sess-1", "tasks")
        tasks.mkdir(parents=True)
        (tasks / "finished.output").touch()  # stale, closed: must not matter
        env = {
            **os.environ, "TMUX": f"{self.sock},1,0", "TMUX_PANE": self.pane,
            "CLAUDE_CODE_TMPDIR": tmp,
        }  # fmt: skip

        def stop():
            subprocess.run(
                ["sh", str(self.HOOK), "done"], env=env, check=True,
                input='{"session_id": "sess-1", "hook_event_name": "Stop"}', text=True,
            )  # fmt: skip
            return self.read().split(" ")[0]

        self.assertEqual(stop(), "done")
        with open(tasks / "bg.output", "w") as out:
            bg = subprocess.Popen(["sleep", "30"], stdout=out)
        self.addCleanup(bg.kill)
        self.assertEqual(stop(), "waiting")
        bg.kill()
        bg.wait()
        self.assertEqual(stop(), "done")


    def test_agy_stop_payloads(self):
        # agy's Stop hook: subagents report it too, and fullyIdle=false means
        # the turn ended with its own background work still running.
        env = {**os.environ, "TMUX": f"{self.sock},1,0", "TMUX_PANE": self.pane, "VTABS": "/nonexistent"}

        def hook(state, payload):
            subprocess.run(["sh", str(self.HOOK), state], env=env, check=True,
                           input=json.dumps(payload), text=True)  # fmt: skip
            return self.read().split(" ")[0]

        root = {"conversationId": "c1", "rootConversationId": "c1", "hookEventName": "Stop"}
        self.assertEqual(hook("working", {"hookEventName": "PreInvocation"}), "working")
        sub = {**root, "conversationId": "c2"}
        self.assertEqual(hook("done", {**sub, "fullyIdle": True}), "working")  # ignored
        self.assertEqual(hook("done", {**root, "fullyIdle": False}), "waiting")
        # A background subagent's tool call must not turn the waiting turn into working.
        self.assertEqual(hook("working", {**sub, "hookEventName": "PreToolUse"}), "waiting")
        self.assertEqual(hook("done", {**root, "fullyIdle": True}), "done")

    def test_agy_hooks_config_is_agys_named_format(self):
        cfg = json.loads(PATH.with_name("agy-hooks.json").read_text())
        hooks = cfg["tmux-agent-status"]
        # agy's events (agy plugin validate): no UserPromptSubmit, no SessionEnd.
        self.assertLessEqual(set(hooks), {"SessionStart", "PreInvocation", "PostInvocation",
                                          "PreToolUse", "PostToolUse", "Stop"})  # fmt: skip
        for entries in hooks.values():
            for entry in entries:
                self.assertEqual(entry["type"], "command")
                self.assertIn("tmux-agent-status.sh", entry["command"])

if __name__ == "__main__":
    unittest.main()
