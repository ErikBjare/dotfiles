"""Restore of the last tmux-resurrect save at server start (home/.tmux/restore-on-start.py).

Run with python3 -m unittest discover -s tests. Each test starts its own tmux
server on a private socket, with HOME in a temp dir; no live tmux or save is touched.
"""

import importlib.util
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "home/.tmux/restore-on-start.py"
RESURRECT = next((d for d in (ROOT / "home/.tmux/plugins/tmux-resurrect", Path.home() / ".tmux/plugins/tmux-resurrect")
                  if (d / "scripts/restore.sh").exists()), None)


@unittest.skipUnless(shutil.which("tmux"), "tmux not installed")
class RestoreOnStartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sock = os.path.join(self.tmp, "default")
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE", "XDG_STATE_HOME")}
        patch = mock.patch.dict(os.environ, dict(env, HOME=self.tmp), clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        spec = importlib.util.spec_from_file_location("restore_on_start", SCRIPT)
        self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)
        self.start(self.sock)
        self.rdir = Path(self.tmp, "resurrect")
        self.rdir.mkdir()
        self.tmux("set", "-g", "@resurrect-dir", str(self.rdir))
        self.tmux("set", "-g", "@restore-on-start", "on")
        self.save("work:1", "work:2", "play:1")

    def start(self, sock):
        subprocess.run(["tmux", "-S", sock, "-f", "/dev/null", "new-session", "-d", "-s", "boot", "sh"], check=True)
        self.addCleanup(subprocess.run, ["tmux", "-S", sock, "kill-server"], capture_output=True)

    def tmux(self, *args):
        return subprocess.run(["tmux", "-S", self.sock, *args], capture_output=True, text=True).stdout.strip()

    def save(self, *windows):
        rows = []
        for w in windows:
            session, index = w.split(":")
            rows.append(["pane", session, index, "1", ":*", "0", "t", f":{self.tmp}", "1", "sh", ":"])
        for w in windows:
            session, index = w.split(":")
            rows.append(["window", session, index, ":w", "1", ":*", "tiled", "off"])
        Path(self.rdir, "save.txt").write_text("".join("\t".join(r) + "\n" for r in rows))
        Path(self.rdir, "last").symlink_to("save.txt")

    def fake_restore(self, body):
        script = Path(self.tmp, ".tmux/plugins/tmux-resurrect/scripts/restore.sh")
        script.parent.mkdir(parents=True)
        script.write_text(f'#!/bin/bash\necho run >> "{self.tmp}/runs"\n{body}')

    def runs(self):
        path = Path(self.tmp, "runs")
        return len(path.read_text().splitlines()) if path.exists() else 0

    def run_script(self, sock=None, start=None):
        pid = self.tmux("display", "-p", "#{pid}")
        self.m.main(sock or self.sock, pid, start or str(int(time.time())))

    def windows(self):
        return set(self.tmux("list-windows", "-a", "-F", "#{session_name}:#{window_index}").splitlines())

    def log(self):
        return Path(self.tmp, ".local/state/tmux/restore-on-start.log").read_text()

    ALL = """tmux new-session -d -s work -x 80 -y 24 sh; tmux move-window -s work:0 -t work:1
tmux new-window -d -t work:2 sh; tmux new-session -d -s play sh; tmux move-window -s play:0 -t play:1
"""

    def test_restores_once_per_server(self):
        self.fake_restore(self.ALL)
        self.run_script()
        self.assertLessEqual({"work:1", "work:2", "play:1"}, self.windows())
        self.assertIn("3 of 3 windows are back", self.log())
        self.run_script()  # a config reload
        self.assertEqual(self.runs(), 1)

    def test_a_client_that_never_gets_an_answer_does_not_stop_it(self):
        # What happened on 2026-12-31, here in the restore itself.
        self.fake_restore("tmux wait-for never\n" + self.ALL)
        with mock.patch.object(self.m, "STUCK", 2):
            self.run_script()
        self.assertIn("ending stuck client", self.log())
        self.assertLessEqual({"work:1", "work:2", "play:1"}, self.windows())
        self.assertEqual(self.runs(), 1)

    def test_tries_once_more_and_reports_what_is_missing(self):
        self.fake_restore("tmux new-session -d -s play sh; tmux move-window -s play:0 -t play:1\n")
        self.run_script()
        self.assertEqual(self.runs(), 2)
        self.assertIn("missing: work:1 work:2", self.log())
        self.assertIn("1 of 3 windows are back", self.log())

    def test_a_restore_that_is_stopped_still_runs_the_post_hook(self):
        self.fake_restore(self.ALL + "tmux set -g @suspended 1\nexec sleep 600\n")
        self.tmux("set", "-g", "@resurrect-hook-post-restore-all", "tmux set -gu @suspended")
        with mock.patch.object(self.m, "RESTORE_WAIT", 3):
            self.run_script()
        self.assertIn("ending it", self.log())
        self.assertEqual(self.tmux("show", "-gqv", "@suspended"), "")
        self.assertIn("3 of 3 windows are back", self.log())

    def test_no_answer_is_not_the_same_as_no_windows(self):
        self.fake_restore(self.ALL)
        real = self.m.tmux
        silent = {"list-windows"}

        def fake(sock, *args, tries=3):
            return None if args[0] in silent else real(sock, *args, tries=tries)

        with mock.patch.object(self.m, "tmux", fake):
            self.run_script()
        self.assertEqual(self.runs(), 1)  # not restored a second time on top
        self.assertIn("can't tell which windows are back", self.log())
        self.assertNotIn("0 of 3", self.log())
        # Never an answer at all: said in the log, not skipped without a word.
        silent.add("show")
        with mock.patch.object(self.m, "tmux", fake):
            self.run_script()
        self.assertIn("nothing restored", self.log())

    def test_a_silent_tmux_gives_none(self):
        with mock.patch.object(self.m.subprocess, "run", side_effect=subprocess.TimeoutExpired("tmux", 5)):
            self.assertIsNone(self.m.tmux(self.sock, "show"))

    def test_leaves_other_servers_alone(self):
        self.fake_restore(self.ALL)
        scratch = os.path.join(self.tmp, "scratch")
        self.start(scratch)
        self.run_script(sock=scratch)
        self.run_script(start=str(int(time.time()) - 3600))  # reloaded, not started
        self.tmux("set", "-g", "@restore-on-start", "off")
        self.run_script()
        self.tmux("set", "-g", "@restore-on-start", "on")
        Path(self.m.HALT).touch()
        self.run_script()
        self.assertEqual(self.runs(), 0)

    @unittest.skipUnless(RESURRECT, "tmux-resurrect not installed")
    def test_with_the_real_plugin(self):
        plugins = Path(self.tmp, ".tmux/plugins")
        plugins.mkdir(parents=True)
        Path(plugins, "tmux-resurrect").symlink_to(RESURRECT)
        self.run_script()
        self.assertLessEqual({"work:1", "work:2", "play:1"}, self.windows(), self.log())

    def test_ps_ages(self):
        self.assertEqual([self.m.seconds(t) for t in ("00:07", "02:03", "1:00:00", "2-01:00:00")],
                         [7, 123, 3600, 2 * 86400 + 3600])


if __name__ == "__main__":
    unittest.main()
