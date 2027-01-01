"""Links and screenshots across ssh panes (home/.tmux/remote.py)."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "home/.tmux"))
import remote  # noqa: E402


class UrlTests(unittest.TestCase):
    def test_urls_in_a_line(self):
        found = [u for _, _, u in remote.urls_in(
            "see https://example.com/a?b=1, then (http://x.org/p) and localhost:5173/app. "
            "Wiki: https://en.wikipedia.org/wiki/Foo_(bar) 0.0.0.0:8000"
        )]  # fmt: skip
        self.assertEqual(found, [
            "https://example.com/a?b=1",
            "http://x.org/p",
            "localhost:5173/app",
            "https://en.wikipedia.org/wiki/Foo_(bar)",
            "0.0.0.0:8000",
        ])  # fmt: skip
        self.assertEqual(remote.urls_in("port 8000, a/b:c, http:// alone"), [])
        # Loopback inside another URI is not a web link.
        for text in ("postgres://u:pw@localhost:5432/db", "redis://localhost:6379", "x.localhost:80"):
            self.assertEqual(remote.urls_in(text), [], text)
        self.assertEqual([u for _, _, u in remote.urls_in("(see http://[::1])")], ["http://[::1]"])

    def test_url_at_position_and_across_wrapped_lines(self):
        width = 20
        url = "http://localhost:5173/some/long/path"
        # Logical lines (capture-pane -J): the first wraps over rows 0-2.
        lines = ["open " + url, "plain", "x" * 12 + "http://a", "bc def"]
        self.assertEqual(remote.url_at(lines, 0, 7, width), url)  # first row
        self.assertEqual(remote.url_at(lines, 2, 0, width), url)  # its last row
        self.assertIsNone(remote.url_at(lines, 0, 1, width))  # "open"
        self.assertIsNone(remote.url_at(lines, 3, 1, width))  # "plain"
        # Ends exactly at the edge without wrapping: not joined with "bc".
        self.assertEqual(remote.url_at(lines, 4, 15, width), "http://a")
        self.assertIsNone(remote.url_at(lines, 9, 1, width))

    def test_messages_are_literal(self):
        calls = []
        with patch.object(remote, "tmux", side_effect=lambda *a: calls.append(a)):
            remote.message("opened https://example.com/#(touch /tmp/pwned)")
        self.assertEqual(calls[-1][-1], "opened https://example.com/##(touch /tmp/pwned)")

    def test_ours_checks_the_process_is_our_forward(self):
        me = {"pid": os.getpid(), "lport": 6001}
        self.assertFalse(remote.ours(me))  # a reused pid: this python, not ssh
        self.assertFalse(remote.ours({"pid": 999999999, "lport": 6001}))

    def test_local_url_forwards_only_a_remote_loopback(self):
        ssh = ("box", ("--", "box"))
        self.assertEqual(
            remote.local_url("localhost:5173/x", ssh), ("http://localhost:5173/x", ("localhost", 5173))
        )
        self.assertEqual(remote.local_url("https://0.0.0.0/x", ssh)[1], ("localhost", 443))
        self.assertEqual(remote.local_url("http://127.0.0.1:9/", ssh)[1], ("127.0.0.1", 9))
        self.assertEqual(remote.local_url("http://[::1]:8080/", ssh)[1], ("::1", 8080))
        self.assertIsNone(remote.local_url("http://localhost:5173/", None)[1])  # local pane
        self.assertIsNone(remote.local_url("https://example.com/", ssh)[1])

    def test_forward_spec_and_free_ports(self):
        self.assertEqual(remote.forward_host("::1"), "[::1]")
        self.assertEqual(remote.forward_host("127.0.0.1"), "127.0.0.1")
        # A port taken on ::1 only (e.g. a local Vite) is not free: a browser
        # resolving localhost to ::1 would reach it instead of the forward.
        import socket
        try:
            s6 = socket.socket(socket.AF_INET6)
            s6.bind(("::1", 0))
        except OSError:
            self.skipTest("no IPv6 loopback")
        with s6:
            port = s6.getsockname()[1]
            s6.listen()
            self.assertFalse(remote.free(port))
        self.assertTrue(remote.free(port))

    def test_forward_runs_one_at_a_time(self):
        import tempfile
        import threading
        active, peak = [0], [0]

        def slow(*a):
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            time.sleep(0.2)
            active[0] -= 1
            return 6001

        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}), \
                patch.object(remote, "_forward", side_effect=slow):  # fmt: skip
            runs = [threading.Thread(target=remote.forward, args=("h", (), "localhost", 80))
                    for _ in range(3)]  # fmt: skip
            for t in runs:
                t.start()
            for t in runs:
                t.join()
        self.assertEqual(peak[0], 1)

    def test_rewrite_port(self):
        self.assertEqual(
            remote.rewrite_port("http://0.0.0.0:5173/a?b#c", 6001), "http://localhost:6001/a?b#c"
        )
        self.assertEqual(remote.rewrite_port("http://u:p@localhost/x", 6002), "http://u:p@localhost:6002/x")


class OpenTests(unittest.TestCase):
    def run_open(self, url, ssh, client_remote=False):
        calls = []

        def fake_tmux(*args):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch.object(remote, "pane_remote", return_value=ssh), \
                patch.object(remote, "forward", return_value=6001) as fwd, \
                patch.object(remote, "client_is_remote", return_value=client_remote), \
                patch.object(remote, "tmux", side_effect=fake_tmux), \
                patch.object(remote.subprocess, "Popen") as popen:  # fmt: skip
            remote.open_url("%1", url)
        opened = popen.call_args.args[0][-1] if popen.called else None
        return opened, fwd.call_args, calls

    def test_remote_localhost_is_forwarded_then_opened_here(self):
        ssh = ("box", ("-p", "2222", "--", "me@box"))
        opened, fwd, _ = self.run_open("localhost:5173/app", ssh)
        self.assertEqual(opened, "http://localhost:6001/app")
        self.assertEqual(fwd.args, ("box", ("-p", "2222", "--", "me@box"), "localhost", 5173))

    def test_other_urls_open_as_they_are(self):
        opened, fwd, _ = self.run_open("https://example.com/", ("box", ("--", "box")))
        self.assertEqual(opened, "https://example.com/")
        self.assertIsNone(fwd)
        opened, fwd, _ = self.run_open("http://localhost:8000/", None)  # a local pane
        self.assertEqual(opened, "http://localhost:8000/")
        self.assertIsNone(fwd)

    def test_only_web_links_open(self):
        for url in ("file:///Applications/Calculator.app", "x-man-page://ls", "ssh://box"):
            opened, fwd, calls = self.run_open(url, None)
            self.assertIsNone(opened, url)
            self.assertTrue(any(c[0] == "display-message" for c in calls))

    def test_bad_urls_and_mosh_panes_give_a_message(self):
        opened, fwd, calls = self.run_open("http://localhost:${PORT}/", ("box", ("--", "box")))
        self.assertIsNone(opened)
        self.assertTrue(any("not a usable URL" in c[-1] for c in calls if c[0] == "display-message"))
        mosh = remote.Unsupported("mosh-client pane: no forwarding or upload, only ssh")
        calls = []
        with patch.object(remote, "pane_remote", side_effect=mosh), \
                patch.object(remote, "tmux", side_effect=lambda *a: calls.append(a)), \
                patch.object(remote, "client_is_remote", return_value=False), \
                patch.object(remote.subprocess, "Popen") as popen:  # fmt: skip
            remote.open_url("%1", "http://localhost:5173/")  # the remote's localhost
            self.assertFalse(popen.called)
            remote.open_url("%1", "https://example.com/")  # fine from anywhere
            self.assertEqual(popen.call_args.args[0][-1], "https://example.com/")

    def test_click_on_a_non_web_hyperlink_copies_the_word(self):
        def fake_tmux(*args):
            out = "40" if "#{pane_width}" in args else "see /tmp/x.py here"
            return subprocess.CompletedProcess(args, 0, out, "")

        with patch.object(remote, "tmux", side_effect=fake_tmux), \
                patch.object(remote, "open_url") as opened, \
                patch.object(remote, "repeated", return_value=False), \
                patch.object(remote, "copy_word") as copied:  # fmt: skip
            remote.click("%1", "5", "0", "file:///tmp/x.py")
            self.assertFalse(opened.called)
            self.assertTrue(copied.called)
            remote.click("%1", "5", "0", "https://example.com/")
            opened.assert_called_once_with("%1", "https://example.com/")

    def app_click(self, rows, x=10, y=5, title="[main] Codex (~)", link="https://x.org/a"):
        """What app_click opens, given the remote tmux's list-panes rows."""
        opened = []

        def fake_tmux(*args):
            return subprocess.CompletedProcess(args, 0, "80" if "#{pane_width}" in args else title, "")

        answer = subprocess.CompletedProcess([], 0 if rows else 1, "\n".join(rows), "")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(remote.vtabs, "cache_dir", return_value=Path(tmp)),
            patch.object(remote, "tmux", side_effect=fake_tmux),
            patch.object(remote, "pane_remote", return_value=("box", ("--", "box"))),
            patch.object(remote.subprocess, "run", return_value=answer) as run,
            patch.object(remote, "open_url", side_effect=lambda pane, url: opened.append(url)),
        ):
            remote.app_click("%1", str(x), str(y), link)
            remote.app_click("%1", str(x), str(y), link)  # the second of a double-click
            if opened:
                remote.click("%1", str(x), str(y), link)  # and the double-click itself
        self.query = run.call_args[0][0][-1] if run.called else None
        return opened

    def test_a_click_on_a_link_opens_once_where_the_remote_program_takes_the_mouse(self):
        codex, claude = "0 80 1 50 1 on bottom", "82 160 1 50 0 on bottom"
        self.assertEqual(self.app_click([codex, claude]), ["https://x.org/a"])
        self.assertIn("-t =main: ", self.query.replace("'", ""))
        self.assertEqual(self.app_click([codex, claude], x=100), [])  # Claude Code: a double-click
        self.assertEqual(self.app_click([codex, claude], y=51), [])  # the status line
        top = ["0 80 0 9 0 on top", "0 80 11 50 1 on top"]
        self.assertEqual(self.app_click(top, y=10), [])  # row 9 under a status line on top
        self.assertEqual(self.app_click(top, y=12), ["https://x.org/a"])
        self.assertEqual(self.app_click([codex], link="file:///etc/passwd"), [])
        # No remote tmux, or no answer from it: the pane's own mouse flag decided.
        self.assertEqual(self.app_click([claude], title="Codex"), ["https://x.org/a"])
        self.assertEqual(self.app_click([]), ["https://x.org/a"])

    def test_a_double_click_counts_from_the_clicks_not_from_slow_answers(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(remote.vtabs, "cache_dir", return_value=Path(tmp)):  # fmt: skip

            def repeated(started, pane="%1", url="https://x.org/a"):
                with patch.object(remote, "STARTED", started):
                    return remote.repeated(pane, url)

            self.assertFalse(repeated(100.4))  # the double-click asks nothing: first
            self.assertTrue(repeated(100.0))  # the first click, held back by ssh
            self.assertTrue(repeated(100.2))
            self.assertFalse(repeated(100.5, url="https://x.org/b"))
            self.assertFalse(repeated(103.0, url="https://x.org/a"))  # clicked again
            self.assertFalse(repeated(103.1, pane="%2"))

    def test_a_remote_client_gets_a_remote_localhost_unforwarded(self):
        opened, fwd, calls = self.run_open(
            "localhost:5173/app", ("box", ("--", "box")), client_remote=True
        )
        self.assertIsNone(opened)
        self.assertIsNone(fwd)  # a forward here would not be on their device
        self.assertIn(("set-buffer", "-w", "http://localhost:5173/app"), calls)

    def test_a_remote_client_gets_the_url_on_its_clipboard(self):
        opened, _, calls = self.run_open("https://example.com/", None, client_remote=True)
        self.assertIsNone(opened)
        self.assertIn(("set-buffer", "-w", "https://example.com/"), calls)


if __name__ == "__main__":
    unittest.main()
