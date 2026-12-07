"""tmux-run (home/.bin/tmux-run) and the fish stable SSH agent socket.

Run with python3 -m unittest discover -s tests. Each tmux test starts its own
tmux server on a private socket; no live tmux is touched.
"""

import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "home/.bin/tmux-run"
FISH_CONFIG = ROOT / "home/.config/fish/config.fish"


@unittest.skipUnless(shutil.which("tmux"), "tmux not installed")
class TmuxRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sock = os.path.join(self.tmp, "s")
        self.tmux("-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "120", "-y", "40", "sh")
        self.addCleanup(self.tmux, "kill-server")
        self.pane = self.tmux("display", "-p", "#{pane_id}").strip()

    def tmux(self, *args):
        return subprocess.run(
            ["tmux", "-S", self.sock, *args], capture_output=True, text=True
        ).stdout

    def run_cli(self, *args, inside=True, timeout=30):
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        if inside:
            # The TMUX env var's first field is the socket path.
            env.update(TMUX=f"{self.sock},0,0", TMUX_PANE=self.pane)
        return subprocess.run(
            [str(RUN), *args], capture_output=True, text=True, env=env,
            cwd=self.tmp, timeout=timeout,
        )

    def start(self, *args):
        r = self.run_cli(*args)
        self.assertEqual(r.returncode, 0, r.stderr)
        pane = r.stdout.strip()
        self.assertRegex(pane, r"^%\d+$")
        return pane

    def output(self, pane):
        return self.tmux("capture-pane", "-p", "-S", "-", "-t", pane)

    def test_start_prints_pane_in_new_detached_window(self):
        pane = self.start("--", "sh", "-c", "sleep 0.2")
        windows = self.tmux("list-windows", "-F", "#{window_active}").split()
        self.assertEqual(windows, ["1", "0"])  # focus stays on the caller's window
        info = self.tmux("display", "-p", "-t", pane, "#{session_name} #{pane_current_path}")
        self.assertEqual(info.split()[0], "t")
        self.assertEqual(os.path.realpath(info.split()[1]), os.path.realpath(self.tmp))

    def test_wait_returns_exit_status(self):
        gate = os.path.join(self.tmp, "go")
        pane = self.start("--", "sh", "-c", 'while [ ! -e "$1" ]; do sleep 0.05; done; exit 3', "sh", gate)
        self.assertEqual(self.run_cli("--status", pane).stdout, "running\n")
        Path(gate).touch()
        r = self.run_cli("--wait", pane)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(r.stdout, f"{pane} exited 3\n")
        self.assertEqual(self.run_cli("--status", pane).stdout, "3\n")
        opts = self.tmux("display", "-p", "-t", pane, "#{pane_dead} #{@run-status} #{@run-done}")
        dead, status, done = opts.split()
        self.assertEqual((dead, status), ("1", "3"))  # pane kept, output visible
        self.assertLess(abs(int(done) - time.time()), 60)

    def test_wait_after_already_done(self):
        pane = self.start("--", "sh", "-c", "exit 4")
        deadline = time.time() + 10
        while self.run_cli("--status", pane).stdout == "running\n" and time.time() < deadline:
            time.sleep(0.1)
        for _ in range(2):  # and again: the status, not a consumed signal, decides
            self.assertEqual(self.run_cli("--wait", pane, timeout=10).returncode, 4)

    def test_args_with_spaces_and_quotes(self):
        args = ["a b", "it's", 'say "hi"', "$HOME", "#{pane_id}", ";", "x;", "y\\;"]
        pane = self.start("--", "printf", "<%s>\\n", *args)
        self.assertEqual(self.run_cli("--wait", pane).returncode, 0)
        lines = self.output(pane).splitlines()
        self.assertEqual([l for l in lines if l.startswith("<")], [f"<{a}>" for a in args])

    def test_command_with_tabs_and_newlines(self):
        pane = self.start("--", "printf '%s\\n' 'a\tb'\nexit 6")
        self.assertEqual(self.run_cli("--status", pane, timeout=10).returncode, 0)
        self.assertEqual(self.run_cli("--wait", pane, timeout=10).returncode, 6)
        self.assertIn(["a", "b"], [l.split() for l in self.output(pane).splitlines()])

    def test_single_argument_ending_in_semicolon(self):
        for cmd in [";", "true;", "echo a\\;"]:
            pane = self.start("--", cmd)
            self.assertEqual(self.tmux("display", "-p", "-t", pane, "#{@run-cmd}"), cmd + "\n")
            self.run_cli("--wait", pane)

    def test_single_argument_runs_in_shell(self):
        pane = self.start("--", "echo hi | tr a-z A-Z && exit 5")
        self.assertEqual(self.run_cli("--wait", pane).returncode, 5)
        self.assertIn("HI", self.output(pane).splitlines())

    def test_target_splits_pane_and_dir(self):
        sub = os.path.join(self.tmp, "sub dir")
        os.mkdir(sub)
        pane = self.start("-t", self.pane, "-d", sub, "--", "pwd")
        self.assertEqual(self.run_cli("--wait", pane).returncode, 0)
        self.assertEqual(self.tmux("list-windows", "-F", "#{window_panes}").split(), ["2"])
        self.assertIn(os.path.realpath(sub), [os.path.realpath(l) for l in self.output(pane).splitlines() if l])

    def test_wait_when_pane_closed_before_finish(self):
        pane = self.start("--", "sleep", "60")
        waiter = subprocess.Popen(
            [str(RUN), "--wait", pane],
            env={**os.environ, "TMUX": f"{self.sock},0,0"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        time.sleep(0.5)
        self.tmux("kill-pane", "-t", pane)
        self.assertEqual(waiter.wait(timeout=15), 255)

    def test_wait_when_wrapper_killed(self):
        pane = self.start("--", "sleep", "60")
        # remain-on-exit is on once tmux-run has returned the pane id.
        pid, roe = self.tmux("display", "-p", "-t", pane, "#{pane_pid} #{remain-on-exit}").split()
        self.assertEqual(roe, "on")
        os.killpg(int(pid), 9)  # no chance to record a status
        r = self.run_cli("--wait", pane, timeout=15)
        # 128+SIGKILL; tmux before 3.3 does not report the signal, so 255 there.
        self.assertIn(r.returncode, (137, 255), r.stderr)

    def test_dir_with_hash(self):
        sub = os.path.join(self.tmp, "proj#S#{pane_id}")
        os.mkdir(sub)
        pane = self.start("-d", sub, "--", "pwd")
        self.assertEqual(self.run_cli("--wait", pane).returncode, 0)
        self.assertIn(os.path.realpath(sub), [os.path.realpath(l) for l in self.output(pane).splitlines() if l])

    def test_errors(self):
        r = self.run_cli("--", "true", inside=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn("pass -t", r.stderr)
        self.assertEqual(self.run_cli("--status", "%999").returncode, 1)
        # A pane tmux-run did not start would never signal: refuse to wait on it.
        self.assertEqual(self.run_cli("--wait", self.pane, timeout=10).returncode, 2)


@unittest.skipUnless(shutil.which("fish"), "fish not installed")
class FishAgentSockTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        os.mkdir(os.path.join(self.home, ".ssh"))
        self.link = os.path.join(self.home, ".ssh/agent.sock")
        self.socks = []
        for name in ("a1", "a2"):
            s = socket.socket(socket.AF_UNIX)
            s.bind(os.path.join(self.home, name))
            self.addCleanup(s.close)
            self.socks.append(os.path.join(self.home, name))
        config = FISH_CONFIG.read_text()
        self.snippet = re.search(r"^# Stable SSH agent.*?^end$", config, re.M | re.S).group(0)

    def fish(self, interactive=True, then="", **env):
        r = subprocess.run(
            ["fish", "--no-config", *(["-i"] if interactive else []), "-c",
             self.snippet + "; " + then + "; echo $SSH_AUTH_SOCK"],
            capture_output=True, text=True,
            env={"HOME": self.home, "PATH": os.environ["PATH"], **env},
        )
        return r.stdout.strip().splitlines()[-1]

    def target(self):
        return os.readlink(self.link) if os.path.islink(self.link) else None

    def test_local_session_untouched(self):
        self.assertEqual(self.fish(SSH_AUTH_SOCK=self.socks[0]), self.socks[0])
        self.assertIsNone(self.target())

    def test_ssh_login_relinks_newest_and_keeps_link_when_stale(self):
        a1, a2 = self.socks
        self.assertEqual(self.fish(SSH_CONNECTION="x", SSH_AUTH_SOCK=a1), self.link)
        self.assertEqual(self.target(), a1)
        self.assertEqual(self.fish(SSH_CONNECTION="x", SSH_AUTH_SOCK=a2), self.link)
        self.assertEqual(self.target(), a2)
        gone = os.path.join(self.home, "gone")
        self.assertEqual(self.fish(SSH_CONNECTION="x", SSH_AUTH_SOCK=gone), self.link)
        self.assertEqual(self.target(), a2)

    def test_concurrent_login_repairs_link_after_newer_disconnects(self):
        a1 = self.socks[0]
        # A shell of login 1 sees login 2 relink and then disconnect (its
        # socket gone); at the next prompt it points the link back at its own.
        newer_gone = f"ln -sfn {self.home}/gone {self.link}; emit fish_prompt"
        self.assertEqual(self.fish(then=newer_gone, SSH_CONNECTION="x", SSH_AUTH_SOCK=a1), self.link)
        self.assertEqual(self.target(), a1)
        # A live newer link is left alone.
        newer_live = f"ln -sfn {self.socks[1]} {self.link}; emit fish_prompt"
        self.fish(then=newer_live, SSH_CONNECTION="x", SSH_AUTH_SOCK=a1)
        self.assertEqual(self.target(), self.socks[1])

    def test_non_interactive_does_not_relink(self):
        self.fish(interactive=False, SSH_CONNECTION="x", SSH_AUTH_SOCK=self.socks[0])
        self.assertIsNone(self.target())


if __name__ == "__main__":
    unittest.main()
