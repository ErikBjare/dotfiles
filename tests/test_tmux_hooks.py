"""Claude Code -> tmux agent-state hook and the tmux autosave loop.

Run with python3 -m unittest discover -s tests. Each test starts its own tmux
server on a private socket; no live tmux or resurrect save is touched.
"""

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "home/.claude/scripts/tmux-agent-status.sh"
AUTOSAVE = ROOT / "home/.tmux/autosave.sh"


@unittest.skipUnless(shutil.which("tmux"), "tmux not installed")
class TmuxServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sock = os.path.join(self.tmp, "s")
        self.tmux("-f", "/dev/null", "new-session", "-d", "-s", "t", "sh")
        self.addCleanup(self.tmux, "kill-server")
        self.pane = self.tmux("display", "-p", "#{pane_id}").strip()

    def tmux(self, *args):
        return subprocess.run(
            ["tmux", "-S", self.sock, *args], capture_output=True, text=True
        ).stdout

    def state(self):
        return self.tmux("display", "-p", "-t", self.pane, "#{@agent-state}").strip()


class HookTests(TmuxServerTest):
    def run_hook(self, *args, tmux_env=True, payload="{}", extra_env=None):
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        # Never the live agy-title.py or ~/.tmux/vtabs.py: this checkout's or none.
        env.update({"AGY_TITLE": "/nonexistent", "VTABS": "/nonexistent", "AGENT_ASK": "/nonexistent", **(extra_env or {})})
        if tmux_env:
            # The TMUX env var's first field is the socket path.
            env.update(TMUX=f"{self.sock},0,0", TMUX_PANE=self.pane)
        return subprocess.run(
            [str(HOOK), *args], input=payload, capture_output=True, text=True, env=env
        )

    def test_states_and_clear(self):
        for state in ["idle", "working", "blocked", "done", "error"]:
            result = self.run_hook(state)
            self.assertEqual((result.returncode, result.stdout), (0, ""))
            self.assertEqual(self.state(), state)
        self.tmux("set-option", "-p", "-t", self.pane, "@agent-harness", "gptme")
        self.run_hook("clear")
        self.assertEqual(self.state(), "")
        self.assertEqual(self.tmux("display", "-p", "-t", self.pane, "#{@agent-harness}").strip(), "")

    def test_unknown_state_is_ignored(self):
        self.run_hook("working")
        self.assertEqual(self.run_hook("bogus").returncode, 0)
        self.assertEqual(self.state(), "working")

    def test_agy_pane_is_titled_after_its_conversation(self):
        import json
        import sqlite3

        db = os.path.join(self.tmp, "summaries.db")
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE conversation_summaries (conversation_id text, title text)")
        con.execute("INSERT INTO conversation_summaries VALUES ('c1', 'Fix the\nflaky test')")
        con.execute("INSERT INTO conversation_summaries VALUES ('sub', 'A subagent')")
        pwned = os.path.join(self.tmp, "pwned")
        evil = f"Fix #12 #(touch {pwned})"
        con.execute("INSERT INTO conversation_summaries VALUES ('c3', ?)", (evil,))
        con.commit()
        con.close()
        env = {"AGY_SUMMARIES_DB": db, "AGY_TITLE": str(ROOT / "home/.tmux/agy-title.py")}

        def hook(state, payload):
            self.run_hook(state, payload=json.dumps(payload), extra_env=env)

        def title():
            return self.tmux("display", "-p", "-t", self.pane, "#{pane_title}").strip()

        def wait(want):
            end = time.time() + 5
            while time.time() < end and title() != want:
                time.sleep(0.05)
            self.assertEqual(title(), want)

        # A subagent's hook never titles the pane.
        hook("working", {"conversationId": "sub", "rootConversationId": "c1"})
        time.sleep(0.5)
        self.assertNotIn("A subagent", title())
        hook("working", {"conversationId": "c1", "rootConversationId": "c1"})
        wait("✦ Fix the flaky test")  # one line: it is a terminal title
        # Known: tool calls stop looking it up; a turn's end looks again.
        self.tmux("select-pane", "-t", self.pane, "-T", "agy")
        hook("working", {"conversationId": "c1"})
        time.sleep(0.5)
        self.assertEqual(title(), "agy")
        hook("done", {"conversationId": "c1"})
        wait("✦ Fix the flaky test")
        # No title yet (or no database): the title is left alone.
        hook("done", {"conversationId": "c2"})
        time.sleep(0.5)
        self.assertEqual(title(), "✦ Fix the flaky test")
        # Model-written text is a title, never a tmux format: nothing runs.
        hook("done", {"conversationId": "c3"})
        wait("✦ " + evil)
        time.sleep(0.3)
        self.assertFalse(os.path.exists(pwned))

    def test_noop_outside_tmux(self):
        result = self.run_hook("working", tmux_env=False)
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertEqual(self.state(), "")


class AutosaveTests(TmuxServerTest):
    def test_saves_once_per_server_and_exits_with_it(self):
        save_dir = os.path.join(self.tmp, "resurrect")
        os.makedirs(save_dir)
        # Stand-in for resurrect's save.sh: same `last` link contract.
        fake_home = os.path.join(self.tmp, "home")
        script = Path(fake_home, ".tmux/plugins/tmux-resurrect/scripts/save.sh")
        script.parent.mkdir(parents=True)
        script.write_text(
            f'#!/bin/sh\necho x >> "{save_dir}/count"\n'
            f'ln -fs count "{save_dir}/last"\n'
        )
        script.chmod(0o755)
        self.tmux("set", "-g", "@resurrect-dir", save_dir)
        env = dict(os.environ, HOME=fake_home, TMPDIR=self.tmp)
        procs = [
            subprocess.Popen(["sh", str(AUTOSAVE), self.sock, "1"], env=env)
            for _ in range(2)
        ]
        time.sleep(2.5)
        # The duplicate loop exits at once; the owner keeps going.
        self.assertEqual(sum(p.poll() is None for p in procs), 1)
        saves = Path(save_dir, "count").read_text().count("x")
        self.assertGreaterEqual(saves, 1)
        self.assertLessEqual(saves, 3)
        # The survivor holds the claim (a server option: it dies with the server).
        owner, = [p for p in procs if p.poll() is None]
        self.assertEqual(self.tmux("show", "-gqv", "@autosave-pid").strip(), str(owner.pid))
        self.tmux("kill-server")
        for p in procs:
            p.wait(timeout=5)

    def test_takes_the_claim_back_from_a_dead_holder(self):
        # A racer that claimed late and was retired leaves its pid behind;
        # the survivor must not exit over it, or no loop would be left.
        fake_home = os.path.join(self.tmp, "home")
        script = Path(fake_home, ".tmux/plugins/tmux-resurrect/scripts/save.sh")
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
        env = dict(os.environ, HOME=fake_home, TMPDIR=self.tmp)
        proc = subprocess.Popen(["sh", str(AUTOSAVE), self.sock, "1"], env=env)
        time.sleep(1.5)
        dead = subprocess.Popen(["true"])
        dead.wait()
        self.tmux("set", "-g", "@autosave-pid", str(dead.pid))
        time.sleep(2)
        self.assertIsNone(proc.poll())
        self.assertEqual(self.tmux("show", "-gqv", "@autosave-pid").strip(), str(proc.pid))
        self.tmux("kill-server")
        proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
