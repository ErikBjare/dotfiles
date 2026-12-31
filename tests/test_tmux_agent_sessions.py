"""~/.tmux/agent-sessions.py (pane -> agent session map saved with each
tmux-resurrect save; tmux-resume-agents) and the @agent-session pane option
that tmux-agent-status.sh records for it.

Run with python3 -m unittest discover -s tests. Tests that need tmux start
their own server on a private socket; HOME is a temp dir, so no live tmux,
resurrect save or transcript is touched.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from test_tmux_hooks import HOOK, ROOT, TmuxServerTest

SCRIPT = ROOT / "home/.tmux/agent-sessions.py"
SID = "11111111-2222-3333-4444-555555555555"


def load():
    spec = importlib.util.spec_from_file_location("agent_sessions", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ArgvTests(unittest.TestCase):
    def setUp(self):
        self.a = load()

    def test_agent_under_an_interpreter(self):
        procs = {
            1: (0, "zsh"),
            2: (1, f"node /usr/lib/node_modules/@openai/codex/bin/codex.js resume -m gpt-x {SID}"),
        }
        harness, words = self.a.agent_process([1, 2], procs)
        self.assertEqual(harness, "codex")
        self.assertEqual(self.a.argv_session(harness, words), SID)
        self.assertEqual(self.a.resume_argv(harness, "X", words), ["codex", "resume", "-m", "gpt-x", "X"])

    def test_interpreter_running_something_else_is_not_an_agent(self):
        procs = {1: (0, "python3 /home/u/.tmux/vtabs.py - render")}
        self.assertEqual(self.a.agent_process([1], procs), (None, []))

    def test_agent_elsewhere_with_the_id_in_argv_counts_as_running(self):
        procs = {7: (1, f"codex resume {SID}")}  # e.g. in another tmux server
        with mock.patch.object(self.a, "process_table", return_value=procs), \
                mock.patch.object(self.a, "collect", return_value=[]), \
                mock.patch.object(self.a, "claude_sessions", return_value={}), \
                mock.patch.object(self.a, "other_servers_sessions", return_value=set()):
            self.assertIn(SID, self.a.running_now()[0])

    def test_resume_keeps_the_flags_that_matter(self):
        words = ["claude", "--dangerously-skip-permissions", "--model", "opus", "first prompt"]
        self.assertEqual(
            self.a.resume_argv("claude", SID, words),
            ["claude", "--dangerously-skip-permissions", "--model", "opus", "--resume", SID],
        )
        self.assertEqual(self.a.resume_argv("agy", SID, ["agy", "-i", "hi"]), ["agy", "--resume", SID])

    def test_gptme_resumes_with_the_program_that_ran_it(self):
        py = "/x/gptme/bin/python3 /home/u/.local/bin/"
        harness, words = self.a.parse_agent(py + "gptme-tui -n blue-fox --no-confirm -m some/model")
        self.assertEqual((harness, self.a.argv_session(harness, words)), ("gptme", "blue-fox"))
        self.assertEqual(self.a.resume_argv(harness, "X", words), ["gptme-tui", "--no-confirm", "--resume", "X"])
        # In the CLI -n is --non-interactive, and a prompt can hold a -y.
        harness, words = self.a.parse_agent(py + "gptme run apt install -y foo -n bar")
        self.assertEqual((harness, self.a.argv_session(harness, words)), ("gptme", None))
        self.assertEqual(self.a.resume_argv(harness, "X", words), ["gptme", "--resume", "--name", "X"])

    def test_other_gptme_programs_are_not_agents(self):
        self.assertEqual(self.a.parse_agent("python3 /home/u/.local/bin/gptme-server serve"), (None, []))


class GptmeLockTests(unittest.TestCase):
    """A real process holding .lock files, as gptme does."""

    def setUp(self):
        self.a = load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a.HOME = os.path.realpath(tmp.name)
        self.logs = Path(self.a.HOME, ".local/share/gptme/logs")
        self.logs.mkdir(parents=True)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in ("GPTME_LOGS_HOME", "XDG_DATA_HOME"):
            os.environ.pop(name, None)

    def hold(self, *names):
        for n in names:
            (self.logs / n).mkdir(parents=True)
            (self.logs / n / ".lock").touch()
            (self.logs / n / "conversation.jsonl").touch()
        code = "import sys; f = [open(p) for p in sys.argv[1:]]; print(flush=True); sys.stdin.read()"
        proc = subprocess.Popen([sys.executable, "-c", code, *(str(self.logs / n / ".lock") for n in names)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(proc.communicate)
        proc.stdout.readline()
        return proc.pid

    def test_logs_folder_follows_gptme(self):
        self.assertEqual(self.a.gptme_logs(), str(self.logs))
        (self.logs).rmdir()
        self.logs.parent.rmdir()
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(self.a.gptme_logs(), f"{self.a.HOME}/Library/Application Support/gptme/logs")
        os.environ["XDG_DATA_HOME"] = "/data"
        self.assertEqual(self.a.gptme_logs(), "/data/gptme/logs")
        os.environ["GPTME_LOGS_HOME"] = "/logs"
        self.assertEqual(self.a.gptme_logs(), "/logs")

    def test_conversation_started_without_a_name(self):
        pid = self.hold("subagent-a", "2026-01-01-blue-fox")
        self.assertEqual(self.a.gptme_session(pid, ["gptme-tui"]), ("2026-01-01-blue-fox", "gptme-lock"))

    def test_the_lock_wins_over_a_name_that_is_not_open(self):
        pid = self.hold("open")
        self.assertEqual(self.a.gptme_session(pid, ["gptme-tui", "-n", "other"])[0], "open")

    def test_without_a_lock_the_name_must_exist(self):
        pid = self.hold()
        self.assertEqual(self.a.gptme_session(pid, ["gptme-tui", "-n", "gone"]), (None, None))
        (self.logs / "kept").mkdir(parents=True)
        (self.logs / "kept/conversation.jsonl").touch()
        self.assertEqual(self.a.gptme_session(pid, ["gptme-tui", "-n", "kept"]), ("kept", "argv"))


class CollectTests(unittest.TestCase):
    def test_claude_started_by_gptme_is_not_the_panes_session(self):
        a = load()
        pane = dict.fromkeys(a.PANE_FIELDS, "")
        pane.update({"pane_id": "%1", "pane_pid": "1", "pane_current_path": "/parent", "target": "s:0.0",
                     "@agent-session": "left-by-an-older-agent"})
        procs = {1: (0, "fish"), 2: (1, "python3 /b/gptme-tui"), 3: (2, "claude hi")}
        record = {"%1": [{"sessionId": SID, "pid": 3, "cwd": "/child"}]}
        with mock.patch.object(a, "list_panes", return_value=[pane]), \
                mock.patch.object(a, "claude_sessions", return_value=record), \
                mock.patch.object(a, "gptme_session", return_value=("blue-fox", "gptme-lock")) as session, \
                mock.patch.object(a, "tmux") as tmux:
            entry, = a.collect(procs)
        tmux.assert_called_once_with("set-option", "-pu", "-t", "%1", "@agent-session")
        session.assert_called_once_with(2, ["gptme-tui"])
        self.assertEqual((entry["harness"], entry["session_id"], entry["cwd"]), ("gptme", "blue-fox", "/parent"))
        self.assertEqual(entry["resume"], ["gptme-tui", "--resume", "blue-fox"])

    def test_a_non_interactive_gptme_run_is_not_resumed(self):
        a = load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        a.HOME = tmp.name
        folder = Path(a.gptme_log("job")).parent
        folder.mkdir(parents=True)
        pane = {**dict.fromkeys(a.PANE_FIELDS, ""), "pane_id": "%1", "pane_pid": "1", "target": "s:0.0"}
        procs = {1: (0, "fish"), 2: (1, "python3 /b/gptme -n do it")}
        for flag, resume in (("false", []), ("true", ["gptme", "--resume", "--name", "job"])):
            (folder / "config.toml").write_text(f"[chat]\ninteractive = {flag}\n")
            with mock.patch.object(a, "list_panes", return_value=[pane]), \
                    mock.patch.object(a, "claude_sessions", return_value={}), \
                    mock.patch.object(a, "gptme_session", return_value=("job", "gptme-lock")):
                entry, = a.collect(procs)
            self.assertEqual(entry["resume"], resume)
        self.assertEqual(a.blocker({**entry, "resume": [], "dest": "%1"}, set(), set(), {}), "one-off run")


class AgentSessionOptionTests(TmuxServerTest):
    def run_hook(self, state, payload):
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        env.update(AGY_TITLE="/nonexistent", VTABS="/nonexistent", AGENT_ASK="/nonexistent",
                   TMUX=f"{self.sock},0,0", TMUX_PANE=self.pane)
        subprocess.run([str(HOOK), state], input=payload, capture_output=True, text=True, env=env)

    def session(self):
        return self.tmux("display", "-p", "-t", self.pane, "#{@agent-session}").strip()

    def test_recorded_at_turn_end_and_cleared_on_session_end(self):
        self.run_hook("working", json.dumps({"session_id": SID}))
        self.assertEqual(self.session(), "")  # not on every tool call
        self.run_hook("done", json.dumps({"session_id": SID}))
        self.assertEqual(self.session(), SID)
        self.run_hook("clear", json.dumps({"session_id": SID}))
        self.assertEqual(self.session(), "")

    def test_not_recorded_on_a_pane_where_gptme_runs(self):
        self.tmux("set", "-p", "-t", self.pane, "@agent-harness", "gptme")
        self.run_hook("done", json.dumps({"session_id": SID}))
        self.assertEqual(self.session(), "")
        self.tmux("set", "-pu", "-t", self.pane, "@agent-harness")  # gptme exited
        self.run_hook("done", json.dumps({"session_id": SID}))
        self.assertEqual(self.session(), SID)

    def test_agy_root_conversation(self):
        self.run_hook("idle", json.dumps({"conversationId": "c1", "rootConversationId": "c1"}))
        self.assertEqual(self.session(), "c1")


class SaveAndResumeTests(TmuxServerTest):
    def setUp(self):
        super().setUp()
        self.a = load()
        self.a.HOME = os.path.join(self.tmp, "home")
        Path(self.a.HOME, ".claude/projects/p").mkdir(parents=True)
        Path(self.a.HOME, ".claude/projects/p", f"{SID}.jsonl").write_text("{}\n")
        env = mock.patch.dict(os.environ, {"TMUX": f"{self.sock},0,0"})
        env.start()
        self.addCleanup(env.stop)
        self.res = os.path.join(self.tmp, "res")
        os.makedirs(self.res)
        self.tmux("set", "-g", "@resurrect-dir", self.res)

    def save(self, _label):
        time.sleep(1.05)  # maps are named by the second
        self.a.cmd_save(None)
        return json.loads(Path(self.res, "last-agents").read_text())

    def test_died_session_is_carried_with_its_flags_then_expires(self):
        # The agent is gone (the pane runs sh) but never ran SessionEnd.
        self.tmux("set", "-p", "-t", self.pane, "@agent-session", SID)
        alive = {"session_id": SID, "harness": "claude", "resume": ["claude", "--model", "opus", "--resume", SID]}
        Path(self.res, "agents_0.json").write_text(json.dumps(
            {"server_pid": self.a.server_info()[0], "server_start": self.a.server_info()[1], "panes": [alive]}))
        Path(self.res, "last-agents").symlink_to("agents_0.json")
        # Another live tmux server's save in between repoints last-agents.
        Path(self.res, "agents_00.json").write_text(json.dumps({"server_pid": 1, "server_start": self.a.server_info()[1], "panes": []}))
        Path(self.res, "last-agents").unlink()
        Path(self.res, "last-agents").symlink_to("agents_00.json")
        entry, = self.save("1")["panes"]
        self.assertEqual((entry["source"], entry["resume"]), ("died", alive["resume"]))
        # Named by this server, so a concurrent save by another can't overwrite it.
        self.assertTrue(os.readlink(Path(self.res, "last-agents")).endswith(f"_{self.a.server_info()[0]}.json"))
        # A day later it expires, and the pane forgets it.
        entry["died_at"] -= self.a.RESTORE_WINDOW + 1
        newest = Path(self.res, "last-agents").resolve()
        doc = json.loads(newest.read_text())
        newest.write_text(json.dumps({**doc, "panes": [entry]}))
        self.assertEqual(self.save("2")["panes"], [])
        self.assertEqual(self.tmux("display", "-p", "-t", self.pane, "#{@agent-session}").strip(), "")
        self.assertEqual(self.save("3")["panes"], [])

    def test_resume_types_into_the_recorded_pane(self):
        mark = os.path.join(self.tmp, "resumed")
        pid, start = self.a.server_info()
        doc = {"saved_at": int(time.time()), "server_pid": pid, "server_start": start, "panes": [{
            "target": "elsewhere:9.9", "pane_id": self.pane, "harness": "claude", "session_id": SID,
            "cwd": self.tmp, "resume": ["touch", mark],
        }]}
        path = os.path.join(self.tmp, "map.json")
        Path(path).write_text(json.dumps(doc))
        args = types.SimpleNamespace(file=path, latest=False, only=None, apply=True,
                                     stagger=0, max_load=1e9)
        with mock.patch.object(self.a, "answer_trust_prompt", return_value=False):
            self.a.cmd_resume(args)
        for _ in range(50):
            if os.path.exists(mark):
                break
            time.sleep(0.1)
        self.assertTrue(os.path.exists(mark))

    def options(self):
        fmt = " ".join("#{%s}" % o for o in ("@agent-state", "@agent-state-since", "@agent-ask", "@agent-seen"))
        return self.tmux("display", "-p", "-t", self.pane, fmt).rstrip("\n").split(" ")

    def report(self, state):
        env = {**os.environ, "TMUX": f"{self.sock},0,0", "TMUX_PANE": self.pane, "HOME": self.a.HOME}
        subprocess.run(["sh", HOOK, state], input="{}", text=True, env=env, check=True)

    def test_save_records_the_last_turn(self):
        for option, value in (("session", SID), ("state", "done"), ("state-since", "1000"), ("seen", "1000")):
            self.tmux("set", "-p", "-t", self.pane, f"@agent-{option}", value)
        with mock.patch.object(self.a, "agent_process", return_value=("claude", ["claude"])):
            entry, = self.save("1")["panes"]
        self.assertEqual([entry[k] for k in ("state", "since", "ask", "seen")], ["done", "1000", "", "1000"])

    def test_resumed_pane_gets_its_last_turn_back(self):
        entry = {"dest": self.pane, "state": "waiting", "since": "1000", "ask": "1000", "seen": ""}
        # Not started yet: nothing to correct, and it is still to do.
        self.assertEqual(self.a.restore_activity([entry], 0), [entry])
        self.assertEqual(self.options()[0], "")
        # Started: the hook says idle as of now.
        self.report("idle")
        self.assertGreater(int(self.options()[1]), 1000)
        self.assertEqual(self.a.restore_activity([entry], 0), [])
        self.assertEqual(self.options(), ["done", "1000", "1000", ""])
        # The next turn counts from its own start.
        self.report("working")
        self.assertGreater(int(self.options()[1]), 1000)

    def test_resume_after_agents_died_under_a_live_tmux(self):
        # The pane still has the dead agent's options; the resumed one reports later.
        for option, value in (("state", "done"), ("state-since", "1000"), ("ask", "900"), ("seen", "1000")):
            self.tmux("set", "-p", "-t", self.pane, f"@agent-{option}", value)
        pid, start = self.a.server_info()
        path = os.path.join(self.tmp, "map.json")
        Path(path).write_text(json.dumps({
            "saved_at": int(time.time()), "server_pid": pid, "server_start": start, "panes": [{
                "target": "elsewhere:9.9", "pane_id": self.pane, "harness": "claude", "session_id": SID,
                "cwd": self.tmp, "state": "done", "since": "1000", "ask": "", "seen": "1000",
                "resume": ["sh", "-c", f"sleep 1; sh {HOOK} idle </dev/null"],
            }]}))
        args = types.SimpleNamespace(file=path, latest=False, only=None, apply=True, stagger=0, max_load=1e9)
        with mock.patch.object(self.a, "answer_trust_prompt", return_value=False), \
                mock.patch.object(self.a, "restore_activity", wraps=self.a.restore_activity) as restore:
            self.a.cmd_resume(args)
        self.assertEqual(restore.call_args_list[1].args[0][0]["session_id"], SID)  # still to do after the first look
        self.assertEqual(self.options(), ["done", "1000", "", "1000"])

    def test_a_new_or_cut_off_turn_is_left_alone(self):
        self.report("working")
        now = self.options()
        self.a.restore_activity([{"dest": self.pane, "state": "done", "since": "1000"}], 0)
        self.assertEqual(self.options(), now)
        self.report("idle")
        now = self.options()
        # Cut off mid-turn, and a map from before `since` was saved.
        for entry in ({"state": "working", "since": "1000"}, {"state": "done"}):
            self.a.restore_activity([{"dest": self.pane, **entry}], 0)
            self.assertEqual(self.options(), now)

    def test_a_turn_sent_to_the_background_is_followed(self):
        home = Path(self.tmp, "home")
        projects = home / ".claude/projects/-x"
        projects.mkdir(parents=True)

        def write(sid, *records):
            (projects / f"{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))

        said = {"type": "user", "message": {"content": "hi"}}
        with mock.patch.object(self.a, "HOME", str(home)):
            write("a", said, {"type": "continued-in", "continuedInSessionId": "b"}, {"type": "mode"})
            self.assertEqual(self.a.continued_in("a"), "a")  # b has no transcript
            write("b", said, {"type": "continued-in", "continuedInSessionId": "c"})
            write("c", said)
            self.assertEqual(self.a.continued_in("a"), "c")
            # The pane's own conversation went on after the hand-over.
            write("b", said, {"type": "continued-in", "continuedInSessionId": "c"}, said)
            self.assertEqual(self.a.continued_in("a"), "b")
            write("b", {"type": "continued-in", "continuedInSessionId": "a"})  # a loop ends
            self.assertIn(self.a.continued_in("a"), ("a", "b"))
            (projects / "d.jsonl").mkdir()  # unreadable: resume it as it is
            self.assertEqual(self.a.continued_in("d"), "d")

    def test_trust_prompt_is_answered_whatever_the_question_says(self):
        def answer(question, down_works=True):
            sent, row = [], [0]

            def fake(*args):
                if args[0] == "send-keys":
                    sent.append(args[-1])
                    row[0] = 1 if args[-1] == "Down" and down_works else row[0]
                mark = ["❯" if row[0] == i else " " for i in range(2)]
                screen = f" {question}\n {mark[0]} No, exit\n {mark[1]} Yes, I trust this folder\n enter to confirm\n"
                return types.SimpleNamespace(stdout=screen)

            with mock.patch.object(self.a, "tmux", fake), mock.patch.object(self.a.time, "sleep"):
                return self.a.answer_trust_prompt("%1", 0.2), sent

        for question in ("Trust this folder?", "Is this a project you created or one you trust?"):
            self.assertEqual(answer(question), (True, ["Down", "Enter"]))
        # Still on "No, exit": Enter would end the session.
        ok, sent = answer("Trust this folder?", down_works=False)
        self.assertFalse(ok)
        self.assertNotIn("Enter", sent)

    def test_session_in_another_tmux_server_counts_as_running(self):
        other = os.path.join(self.tmp, "other")  # same socket directory
        subprocess.run(["tmux", "-S", other, "-f", "/dev/null", "new-session", "-d", "sh"], check=True)
        self.addCleanup(subprocess.run, ["tmux", "-S", other, "kill-server"], capture_output=True)
        subprocess.run(["tmux", "-S", other, "set", "-p", "@agent-session", "codex-elsewhere"], check=True)
        self.assertIn("codex-elsewhere", self.a.running_now()[0])

    def test_latest_prefers_this_servers_map(self):
        pid, start = self.a.server_info()
        Path(self.res, "agents_1.json").write_text(json.dumps({"server_pid": pid, "server_start": start, "panes": []}))
        Path(self.res, "agents_2.json").write_text(json.dumps({"server_pid": 1, "server_start": start, "panes": []}))
        args = types.SimpleNamespace(file=None, latest=True)
        self.assertEqual(os.path.basename(self.a.load_map(args)[0]), "agents_1.json")

    def test_restore_source_skips_a_live_servers_map(self):
        pid, start = self.a.server_info()
        before = start - 60
        dead = subprocess.Popen(["true"])
        dead.wait()
        # Both saved before this server started: one by a dead server (the
        # restore source), a newer one by a tmux server that still runs.
        Path(self.res, "agents_1.json").write_text(json.dumps(
            {"server_pid": dead.pid, "server_start": before, "saved_at": before + 1, "panes": []}))
        live_tmux = subprocess.run(["ps", "-o", "pid=", "-p", str(pid)], capture_output=True, text=True)
        self.assertTrue(live_tmux.stdout.strip())
        Path(self.res, "agents_2.json").write_text(json.dumps(
            {"server_pid": pid, "server_start": start, "saved_at": before + 2, "panes": []}))
        # The same pid with another start time is a predecessor that died
        # (pid reuse), not a live server: that map is the restore source.
        Path(self.res, "agents_3.json").write_text(json.dumps(
            {"server_pid": pid, "server_start": before - 3600, "saved_at": before + 3, "panes": []}))
        args = types.SimpleNamespace(file=None, latest=False)
        self.assertEqual(os.path.basename(self.a.load_map(args)[0]), "agents_3.json")
        Path(self.res, "agents_3.json").unlink()
        self.assertEqual(os.path.basename(self.a.load_map(args)[0]), "agents_1.json")

    def test_only_another_live_servers_map_is_never_chosen(self):
        pid, start = self.a.server_info()
        Path(self.res, "agents_1.json").write_text(json.dumps(
            {"server_pid": pid, "server_start": start - 60, "saved_at": start + 5, "panes": []}))
        for latest in (False, True):
            with self.assertRaises(SystemExit):
                self.a.load_map(types.SimpleNamespace(file=None, latest=latest))

    def test_restored_pane_must_still_be_in_the_saved_directory(self):
        target = self.tmux("display", "-p", "-t", self.pane, "#{session_name}:#{window_index}.#{pane_index}").strip()
        e = {"target": target, "pane_id": "%999", "harness": "claude", "session_id": SID,
             "cwd": self.tmp, "pane_cwd": "/somewhere/else", "resume": ["true"]}
        e["dest"] = e["target"]  # another server's map: by position
        why = self.a.blocker(e, *self.a.current_state())
        self.assertTrue(why and why.startswith("pane moved?"), why)


if __name__ == "__main__":
    unittest.main()
