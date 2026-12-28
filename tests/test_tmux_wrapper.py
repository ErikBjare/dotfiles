"""home/.bin/tmux: the version-matching wrapper.

Run with python3 -m unittest discover -s tests. The "tmux" binaries are stubs
that print their name and arguments, so no tmux is needed or touched.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

WRAPPER = Path(__file__).resolve().parents[1] / "home/.bin/tmux"
STUB = """#!/bin/sh
case "$*" in
    -V) echo "tmux {version}"; exit ;;
    *"list-sessions -F #{{version}}") echo "3.5a"; exit ;;
esac
printf '%s' "{version}"
printf '|%s' "$@"
"""
FILTER = "|-f|#{?@vtabs,0,1}"


class TmuxWrapperTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        self.bin = self.home / "real"
        self.stub(self.bin / "tmux", "3.8")
        self.stub(self.home / "stash/3.5a/tmux", "3.5a")
        self.path = f"{self.bin}:/usr/bin:/bin"

    def stub(self, path, version):
        path.parent.mkdir(parents=True)
        path.write_text(STUB.format(version=version))
        path.chmod(0o755)

    def run_wrapper(self, *args, path=None, **env):
        env = {"HOME": str(self.home), "TMUX_STASH": str(self.home / "stash"), "PATH": path or self.path, **env}
        return subprocess.run([str(WRAPPER), *args], capture_output=True, text=True, env=env).stdout

    def client(self, *args):
        return self.run_wrapper(*args).split("|")[0]

    def test_attach_and_new_use_the_servers_version(self):
        for args in ([], ["a"], ["attach", "-t", "x"], ["-u", "new-session"], ["-S", "/s", "attach-session"]):
            self.assertEqual(self.client(*args), "3.5a", args)

    def test_attach_later_in_a_command_chain(self):
        args = ["-u", "set", "-g", "status-left", "", ";", "attach-session", "-t", "=main"]
        self.assertEqual(self.run_wrapper(*args), "3.5a|" + "|".join(args))
        self.assertEqual(self.client("set", "-g", "mouse", "on;", "attach"), "3.5a")

    def test_moshis_picker_does_not_blank_the_bar_for_everybody(self):
        blank = ["set", "-g", "status-right", "", ";"]
        attach = ["attach-session", "-t", "=main"]
        self.assertEqual(self.run_wrapper("-u", *blank, *attach), "3.5a|-u|" + "|".join(attach))
        self.assertEqual(self.run_wrapper("-S", "/s", "set-option", *blank[1:], *attach), "3.5a|-S|/s|" + "|".join(attach))
        self.assertEqual(self.run_wrapper("set", "-g", "mouse", "on", ";", *blank, *attach), "3.5a|set|-g|mouse|on|;|" + "|".join(attach))
        # The same words inside another command are its arguments.
        sent = ["send-keys", "-t", "x", *blank, *attach]
        self.assertEqual(self.run_wrapper(*sent), "3.5a|" + "|".join(sent))
        # Setting it to something, or without attaching, is somebody's own wish.
        for args in (
            ["set", "-g", "status-right", "x", ";", *attach],
            ["set", "-g", "status-right", ""],
            ["new-session", "-d", ";", *blank, "refresh-client"],
            [*blank, "new-session", "-d"],
        ):
            self.assertEqual(self.run_wrapper(*args).split("|", 1)[1], "|".join(args))

    def test_other_commands_pass_through(self):
        for args in (
            ["list-panes", "-a"],
            ["list-windows", "-F", "#{window_panes}"],
            ["send-keys", "attach"],
            ["send-keys", "a\\;", "attach"],
            ["set", "-g", "mouse", "on", ";", "refresh-client"],
        ):
            self.assertEqual(self.run_wrapper(*args), "3.8|" + "|".join(args))

    def test_moshi_over_ssh_does_not_list_vtabs_panes(self):
        moshi = f"{self.home}/.local/bin:{self.home}/bin:{self.home}/.linuxbrew/bin:{self.path}"
        self.assertEqual(
            self.run_wrapper("-S", "/s", "list-panes", "-a", "-F", "#{pane_id} x", path=moshi),
            f"3.8|-S|/s|list-panes{FILTER}|-a|-F|#{{pane_id}} x",
        )
        # tmux uses the last -f, so the caller's own filter still wins.
        self.assertEqual(self.run_wrapper("list-panes", "-f", "1", path=moshi), f"3.8|list-panes{FILTER}|-f|1")
        self.assertEqual(self.run_wrapper("list-panes", "-F", "-foo", path=moshi), f"3.8|list-panes{FILTER}|-F|-foo")
        self.assertEqual(
            self.run_wrapper("list-windows", "-F", "#{window_panes}|#{==:#{window_panes},1}|z", path=moshi),
            "3.8|list-windows|-F|#{n:#{P:#{?@vtabs,,x}}}|#{==:#{n:#{P:#{?@vtabs,,x}}},1}|z",
        )
        self.assertEqual(self.run_wrapper("list-panes", path=moshi, TMUX="/s,1,0"), "3.8|list-panes")

    def test_moshi_daemon_does_not_list_vtabs_panes(self):
        # A script's process name is its interpreter's on macOS and its own on
        # Linux, so stand in for ps instead of faking a parent called moshi-hook.
        for comm, extra in (("/Users/x/.local/bin/moshi-hook", FILTER), ("moshi-hook", FILTER), ("fish", "")):
            ps = self.bin / "ps"
            ps.write_text(f"#!/bin/sh\necho {comm}\n")
            ps.chmod(0o755)
            self.assertEqual(self.run_wrapper("list-panes", "-a"), f"3.8|list-panes{extra}|-a", comm)


if __name__ == "__main__":
    unittest.main()
