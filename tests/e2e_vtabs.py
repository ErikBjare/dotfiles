#!/usr/bin/env python3
"""End-to-end checks of the vtabs sidebar: real tmux, real sidebars, a real
"remote" tmux reached the way ssh and mosh reach one. On demand, not part of
the unit suite (it takes ~30 s and needs a C compiler):

    python3 tests/e2e_vtabs.py [-v] [--keep] [--vtabs PATH]

--vtabs runs another vtabs.py (e.g. master's, to see a scenario fail before a
fix); --keep leaves the servers up and prints how to attach to them.

Setup (all under one temp dir, nothing live is touched; every tmux call names
its socket):
- "remote": a tmux server titled like one started over ssh ("win @ host",
  master.conf), with two attached sessions, as on erb-main3: alpha (a
  "phone" client, another size) and beta.
- "local": a tmux server with vtabs.conf, one attached client (a pty kept
  drained), its windows running shells.
- fake `ssh` and `mosh-client`: one small C program under both names. It
  runs $FAKECONN_CMD (a tmux attach to the remote) as its child, so tmux
  sees a foreground "ssh"/"mosh-client" and ps shows the argv vtabs parses
  (mosh's "-# ARGS |" form included).
- the sidebars' `ssh` (their PATH): runs the poll command against the remote
  server, as a real ssh would on the host.

Scenarios: ssh and mosh windows name the remote session they show; a
disconnect keeps the session and tree; switching windows shows a sidebar
frame that does not change a moment later (the "jank").
"""

import argparse
import os
import pty
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VTABS = ROOT / "home/.tmux/vtabs.py"
CONF = ROOT / "home/.tmux/vtabs.conf"
SETTLE = 1.5  # seconds after a switch by which a sidebar has reacted

FAKECONN_C = r"""
#include <stdlib.h>
#include <sys/wait.h>
#include <unistd.h>
/* Runs $FAKECONN_CMD as a child and waits: the foreground process keeps
   this program's name (ssh, mosh-client) and argv. */
int main(void) {
    const char *cmd = getenv("FAKECONN_CMD");
    if (!cmd) return 255;
    pid_t pid = fork();
    if (pid == 0) { execl("/bin/sh", "sh", "-c", cmd, (char *)0); _exit(127); }
    int status;
    while (waitpid(pid, &status, 0) < 0) {}
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
"""

POLL_SSH = """#!/bin/sh
# The sidebars' ssh: run the remote command (the last argument) on the
# "remote" tmux server, as sshd would on the host.
for last; do :; done
unset TMUX
TMUX_TMPDIR="$E2E_REMOTE_TMPDIR" exec /bin/sh -c "$last"
"""

OPTS = argparse.Namespace(keep=False, vtabs=VTABS)


class Pty:
    """A tmux client on a pty, its output drained in a thread (an undrained
    pty blocks tmux, and on macOS a killed client's exit)."""

    def __init__(self, argv, env, cols, rows):
        import fcntl
        import struct
        import termios

        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execvpe(argv[0], argv, env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        self.alive = True
        threading.Thread(target=self.drain, daemon=True).start()

    def drain(self):
        while self.alive:
            try:
                if select.select([self.fd], [], [], 0.1)[0]:
                    os.read(self.fd, 65536)
            except OSError:
                return

    def close(self):
        self.alive = False
        try:
            os.kill(self.pid, 9)
        except OSError:
            pass
        time.sleep(0.15)
        os.close(self.fd)
        os.waitpid(self.pid, 0)


class E2E(unittest.TestCase):
    """One shared setup; tests run in name order (test_1_..., test_2_...)."""

    @classmethod
    def setUpClass(cls):
        for tool in ("tmux", "cc"):
            if not shutil.which(tool):
                raise unittest.SkipTest(f"{tool} not installed")
        cls.tmp = Path(tempfile.mkdtemp(prefix="vte2e-"))
        cls.bin = cls.tmp / "bin"  # the panes' fake ssh / mosh-client
        cls.poll = cls.tmp / "poll"  # the sidebars' ssh
        cls.rdir = cls.tmp / "r"  # the remote server's TMUX_TMPDIR
        for d in (cls.bin, cls.poll, cls.rdir):
            d.mkdir()
        src = cls.tmp / "fakeconn.c"
        src.write_text(FAKECONN_C)
        subprocess.run(["cc", "-o", str(cls.bin / "ssh"), str(src)], check=True)
        shutil.copy(cls.bin / "ssh", cls.bin / "mosh-client")
        (cls.poll / "ssh").write_text(POLL_SSH)
        (cls.poll / "ssh").chmod(0o755)

        base = {k: v for k, v in os.environ.items() if not k.startswith("TMUX")}
        cls.renv = {**base, "TMUX_TMPDIR": str(cls.rdir)}
        cls.rsock = cls.rdir / f"tmux-{os.getuid()}" / "default"
        cls.rsock.parent.mkdir(mode=0o700)  # -S does not create it, plain tmux does
        rconf = cls.tmp / "remote.conf"
        rconf.write_text(textwrap.dedent("""\
            set -g base-index 1
            set -g set-titles on
            set -g set-titles-string "#W @ #h"
            set -g automatic-rename off
            set -g status off
            set -g default-shell /bin/sh
        """))
        cls.rtmux("-f", str(rconf), "new-session", "-d", "-s", "alpha", "-n", "alpha-win",
                  "-x", "80", "-y", "24", "exec sleep 3600")  # fmt: skip
        cls.rtmux("new-session", "-d", "-s", "beta", "-n", "beta-win", "exec sleep 3600")
        assert cls.rtmux("list-sessions", "-F", "#S").split() == ["alpha", "beta"], "remote tmux"
        for session, title in (("alpha", "✳ Alpha task"), ("beta", "✳ Beta task")):
            cls.rtmux("select-pane", "-t", f"{session}:1", "-T", title)
        cls.clients = [Pty(["tmux", "-S", str(cls.rsock), "attach", "-t", "alpha"],
                           {**cls.renv, "TERM": "xterm-256color"}, 80, 24)]  # the phone

        cls.lsock = cls.tmp / "l"
        cls.lenv = {
            **base, "XDG_CACHE_HOME": str(cls.tmp / "cache"), "XDG_STATE_HOME": str(cls.tmp),
            "AW_URL": "http://127.0.0.1:9", "E2E_REMOTE_TMPDIR": str(cls.rdir),
            "PATH": f"{cls.poll}:{os.environ['PATH']}", "PS1": "$ ", "ENV": "",
        }  # fmt: skip
        vconf = cls.tmp / "vtabs.conf"
        vconf.write_text(CONF.read_text().replace("~/.tmux/vtabs.py", str(OPTS.vtabs)))
        lconf = cls.tmp / "local.conf"
        lconf.write_text(textwrap.dedent(f"""\
            set -g base-index 1
            set -g mouse on
            set -g status off
            set -g @vtabs-enabled on
            set -g @vtabs-widget none
            set -g default-shell /bin/sh
            source {vconf}
        """))
        cls.ltmux("-f", str(lconf), "new-session", "-d", "-s", "main", "-x", "120", "-y", "30")
        for _ in range(4):
            cls.ltmux("new-window", "-t", "main")
        cls.ltmux("select-window", "-t", "main:1")
        cls.clients.append(Pty(["tmux", "-S", str(cls.lsock), "attach", "-t", "main"],
                               {**cls.lenv, "TERM": "xterm-256color"}, 120, 30))  # fmt: skip
        cls.wait(lambda: len(cls.sidebars()) == 5, "a sidebar in every window")

    @classmethod
    def tearDownClass(cls):
        if OPTS.keep:
            print(f"\nkept: tmux -S {cls.lsock} attach   (remote: tmux -S {cls.rsock} attach)")
            return
        for c in cls.clients:
            c.close()
        cls.ltmux("kill-server")
        cls.rtmux("kill-server")
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ------------------------------------------------------------ helpers

    @classmethod
    def ltmux(cls, *args):
        return subprocess.run(["tmux", "-S", str(cls.lsock), *args], env=cls.lenv,
                              capture_output=True, text=True, timeout=20).stdout  # fmt: skip

    @classmethod
    def rtmux(cls, *args):
        return subprocess.run(["tmux", "-S", str(cls.rsock), *args], env=cls.renv,
                              capture_output=True, text=True, timeout=20).stdout  # fmt: skip

    @classmethod
    def wait(cls, check, what, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            if check():
                return
            time.sleep(0.2)
        raise AssertionError(f"timed out waiting for {what}\n{cls.dump()}")

    @classmethod
    def sidebars(cls):
        """{window index: sidebar pane id}."""
        out = cls.ltmux("list-panes", "-s", "-t", "main", "-F",
                        "#{window_index} #{pane_id} #{@vtabs}")  # fmt: skip
        return {i: p for i, p, mark in (line.split(" ") for line in out.splitlines()) if mark == "1"}

    @classmethod
    def frame(cls, window):
        pane = cls.sidebars()[window]
        return cls.ltmux("capture-pane", "-p", "-t", pane).rstrip("\n")

    @classmethod
    def dump(cls):
        try:
            shown = cls.ltmux("display", "-p", "#{window_index}").strip()
            return f"--- sidebar of window {shown} ---\n" + cls.frame(shown)
        except Exception as e:  # noqa: BLE001 - diagnostics only
            return f"(no frame: {e})"

    def type(self, window, line):
        self.ltmux("send-keys", "-t", self.real_pane(window), line, "Enter")

    def real_pane(self, window):
        out = self.ltmux("list-panes", "-t", f"main:{window}", "-F", "#{pane_id} #{@vtabs}")
        return next(p for p, mark in (line.split(" ") for line in out.splitlines()) if mark != "1")

    def connect(self, window, program, session, args):
        """Run the fake `program` in a window's shell, attached to `session`."""
        cmd = f"env -u TMUX TMUX_TMPDIR={shlex.quote(str(self.rdir))} tmux attach -t {session}"
        argv = " ".join(shlex.quote(a) for a in (str(self.bin / program), *args))
        self.ltmux("select-window", "-t", f"main:{window}")
        self.ltmux("send-keys", "-t", self.real_pane(window), f"FAKECONN_CMD={shlex.quote(cmd)} {argv}", "Enter")

    # ------------------------------------------------------------ scenarios

    def test_1_ssh_window_names_the_session_it_shows(self):
        # Two sessions are attached on the host and the title ("beta-win @
        # host") names none: the window it shows does.
        self.connect(2, "ssh", "beta", ["-p", "22", "fakehost"])
        self.wait(lambda: "⇄ fakehost · beta" in self.frame("2"), "ssh window labelled with its session")
        self.wait(lambda: "↳1 Beta task" in self.frame("2"), "the session's windows nested under it")
        self.assertNotIn("Alpha task", self.frame("2"))  # alpha: listed at the bottom, by name

    def test_2_mosh_window_names_the_session_it_shows(self):
        # mosh-client prefixes the remote title with "[mosh] "; the fake
        # cannot, so the remote titles alpha that way.
        self.rtmux("set-option", "-t", "alpha", "set-titles-string", "[mosh] #W @ #h")
        self.connect(3, "mosh-client", "alpha", ["-# fakehost |", "127.0.0.1", "60001"])
        self.wait(lambda: "⇄ fakehost · alpha" in self.frame("3"), "mosh window labelled with its session")
        self.wait(lambda: "↳1 Alpha task" in self.frame("3"), "the session's windows nested under it")
        self.assertIn("⇄ fakehost · beta", self.frame("3"))  # the ssh window still right

    def test_3_disconnect_keeps_session_and_tree(self):
        self.rtmux("detach-client", "-s", "beta")
        self.ltmux("select-window", "-t", "main:2")
        self.wait(lambda: "fakehost: disconnected" in self.frame("2"), "disconnected marker")
        frame = self.frame("2")
        self.assertIn("⇄ fakehost · beta", frame)
        self.assertIn("Beta task", frame)  # the last tree, dimmed

    def test_4_switching_shows_a_settled_frame(self):
        # Changes made while window 1 is shown: a state, a title. Every
        # hidden sidebar must already show them when its window is selected.
        self.ltmux("select-window", "-t", "main:1")
        p4, p5 = self.real_pane(4), self.real_pane(5)
        self.type(4, "exec sleep 3600")
        self.type(5, "exec sleep 3600")
        self.wait(
            lambda: (
                self.ltmux("display", "-p", "-t", p4, "#{pane_current_command}").strip() == "sleep"
                and self.ltmux("display", "-p", "-t", p5, "#{pane_current_command}").strip() == "sleep"
            ),
            "windows 4 and 5 running sleep",
        )
        self.ltmux("select-pane", "-t", p4, "-T", "✳ Task four")
        time.sleep(2 * SETTLE)
        now = str(int(time.time()))
        self.ltmux("set-option", "-p", "-t", p4, "@agent-state", "done", ";",
                   "set-option", "-p", "-t", p4, "@agent-state-since", now, ";",
                   "select-pane", "-t", p5, "-T", "✳ Renamed five")  # fmt: skip
        time.sleep(2 * SETTLE)  # the shown sidebar notices (polls every second)
        unstable = []
        for window in ["4", "5", "2", "1"]:
            side = self.sidebars()[window]
            # Select and capture in one tmux command: nothing can redraw
            # between them. This is the frame the switch shows.
            first = self.ltmux("select-window", "-t", f"main:{window}", ";",
                               "capture-pane", "-p", "-t", side).rstrip("\n")  # fmt: skip
            time.sleep(SETTLE)
            settled = self.frame(window)
            if first != settled:
                unstable.append(f"window {window}, on switch:\n{first}\n--- {SETTLE}s later:\n{settled}")
        self.assertEqual(unstable, [], "\n\n".join(unstable))
        frame = self.frame("1")
        self.assertIn("Task four", frame)
        self.assertIn("Renamed five", frame)

    def test_5_clicks_beside_a_local_agent_focus_the_pane_the_row_names(self):
        # Window 4 holds a local agent (test 4); put an ssh pane beside it.
        self.rtmux("new-window", "-d", "-t", "beta", "-n", "gamma-win", "exec sleep 3600")
        self.rtmux("select-pane", "-t", "beta:2", "-T", "✳ Gamma task")
        self.ltmux("select-window", "-t", "main:4")
        agent = self.real_pane(4)
        ssh = self.ltmux("split-window", "-h", "-P", "-F", "#{pane_id}", "-t", agent).strip()
        cmd = f"env -u TMUX TMUX_TMPDIR={shlex.quote(str(self.rdir))} tmux attach -t beta"
        self.ltmux("send-keys", "-t", ssh, f"FAKECONN_CMD={shlex.quote(cmd)} {self.bin / 'ssh'} fakehost", "Enter")
        self.ltmux("select-pane", "-t", agent)
        self.wait(lambda: "↳2 Gamma task" in self.frame("4"), "the remote windows beside the local agent")

        def click(window, text, after=""):
            lines = self.frame(window).split("\n")
            start = next(i for i, line in enumerate(lines) if after in line)
            y = next(i for i, line in enumerate(lines) if i >= start and text in line) + 1
            os.write(self.clients[1].fd, f"\x1b[<0;5;{y}M\x1b[<0;5;{y}m".encode())

        def at(pane):
            return lambda: self.ltmux("display", "-p", "-t", "main:", "#{pane_id}").strip() == pane

        click("4", "Gamma task")
        self.wait(at(ssh), "focus in the ssh pane after clicking a remote row")
        self.wait(lambda: self.rtmux("display", "-p", "-t", "beta:", "#{window_index}").strip() == "2",
                  "the clicked remote window")  # fmt: skip
        click("4", "Task four")
        self.wait(at(agent), "focus back in the local agent after clicking its row")
        click("4", "⇄ fakehost · beta", after="Task four")
        self.wait(at(ssh), "focus in the ssh pane after clicking the host line")
        # The same from another window's sidebar.
        for text, pane in (("Task four", agent), ("Beta task", ssh)):
            self.ltmux("select-window", "-t", "main:1")
            time.sleep(SETTLE)
            click("1", text, after="Task four")
            self.wait(at(pane), f"focus after clicking {text!r} from window 1")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--keep", action="store_true", help="leave the tmux servers running")
    parser.add_argument("--vtabs", type=Path, default=VTABS, help="vtabs.py to test")
    parser.add_argument("-v", action="store_true", help="verbose")
    args = parser.parse_args()
    OPTS.keep, OPTS.vtabs = args.keep, args.vtabs.resolve()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(E2E)
    result = unittest.TextTestRunner(verbosity=2 if args.v else 1, failfast=False).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
