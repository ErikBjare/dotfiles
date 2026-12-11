"""vtabs-find-url.py: the active browser tab from ActivityWatch (no browser scripting)."""

import json
import os
import socket
import subprocess
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "home/.tmux/vtabs-find-url.py"
HOST = socket.gethostname()


def stamp(ago):
    return (datetime.now(timezone.utc) - timedelta(seconds=ago)).isoformat()


class FakeAW:
    """buckets: {id: (meta, [events])}"""

    def __init__(self, buckets):
        data = buckets

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/api/0/buckets/":
                    body = {b: m for b, (m, _) in data.items()}
                else:
                    body = data[path.split("/")[4]][1]
                    if body is None:  # e.g. the bucket was deleted between the two requests
                        self.send_error(404)
                        return
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()


def window(*apps, title=""):
    meta = {"type": "currentwindow", "hostname": HOST, "last_updated": stamp(1)}
    return meta, [{"data": {"app": a, "title": title}} for a in apps]


def web(url, ago=5, hostname="unknown", title=""):
    meta = {"type": "web.tab.current", "hostname": hostname, "last_updated": stamp(ago)}
    return meta, [{"data": {"url": url, "title": title}}]


class FindUrlTests(unittest.TestCase):
    def run_with(self, buckets):
        aw = FakeAW(buckets)
        self.addCleanup(aw.close)
        # No osascript reachable; a configured proxy must not intercept local AW.
        env = {**os.environ, "AW_URL": aw.url, "PATH": "/nonexistent",
               "http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "no_proxy": "", "NO_PROXY": ""}
        r = subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=20)
        return r.returncode, r.stdout.strip()

    def test_focused_browser_skipping_the_launcher(self):
        got = self.run_with({
            "aw-watcher-window_h": window("Raycast", "Firefox", "Ghostty"),
            "aw-watcher-web-firefox": web("https://github.com/o/r/pull/1"),
            "aw-watcher-web-brave": web("https://github.com/o/r/pull/2", ago=1),
        })
        self.assertEqual(got, (0, "https://github.com/o/r/pull/1"))

    def test_not_a_browser_uses_the_latest_local_tab(self):
        got = self.run_with({
            "aw-watcher-window_h": window("Ghostty"),
            "aw-watcher-web-firefox": web("https://github.com/o/r/pull/1", ago=60),
            "aw-watcher-web-brave": web("https://github.com/o/r/pull/2", ago=5),
            # Synced from another machine: never this one's tab, however fresh.
            "aw-watcher-web-chrome-synced-from-x": web("https://github.com/o/r/pull/3", ago=0),
        })
        self.assertEqual(got, (0, "https://github.com/o/r/pull/2"))

    def test_focused_browser_without_a_tab_never_uses_another_browsers(self):
        for app in ("Google Chrome", "Brave Browser"):  # no osascript reachable / no AppleScript
            code, out = self.run_with({
                "aw-watcher-window_h": window(app),
                "aw-watcher-web-firefox": web("https://github.com/o/r/pull/1"),
            })
            self.assertEqual(code, 1, app)
            self.assertIn(f"no tab for {app}", out)

    def test_github_title_of_the_focused_window_wins(self):
        title = "Fix it by me · Pull Request #12 · o/app - github.com/ — Main"
        got = self.run_with({
            "aw-watcher-window_h": window("Raycast", "Safari", title=title),  # Safari: no watcher, no osascript
            "aw-watcher-web-firefox": web("https://github.com/o/r/pull/1"),
        })
        self.assertEqual(got, (0, "o/app#12"))
        issue = "Crash on start · Issue #7 · o/app · GitHub — Mozilla Firefox"
        self.assertEqual(self.run_with({"aw-watcher-window_h": window("Firefox", title=issue)}), (0, "o/app#7"))

    def test_chromium_browsers_use_the_chrome_named_watcher(self):
        got = self.run_with({
            "aw-watcher-window_h": window("Vivaldi"),
            "aw-watcher-web-chrome": web("https://github.com/o/r/pull/3"),
        })
        self.assertEqual(got, (0, "https://github.com/o/r/pull/3"))
        # Its own bucket wins over a fresher one from a running Chrome.
        got = self.run_with({
            "aw-watcher-window_h": window("Brave Browser"),
            "aw-watcher-web-brave_h": web("https://github.com/o/r/pull/4", ago=60),
            "aw-watcher-web-chrome_h": web("https://github.com/o/r/pull/5", ago=1),
        })
        self.assertEqual(got, (0, "https://github.com/o/r/pull/4"))

    def test_tab_from_another_window_is_refused(self):
        code, out = self.run_with({
            "aw-watcher-window_h": window("Firefox", title="Dashboard — Mozilla Firefox"),
            "aw-watcher-web-firefox": web("https://github.com/o/r/pull/1", title="Other PR · o/r"),
        })
        self.assertEqual(code, 1)
        self.assertIn("not the tab ActivityWatch saw last", out)
        got = self.run_with({
            "aw-watcher-window_h": window("Firefox", title="Docs page — Mozilla Firefox"),
            "aw-watcher-web-firefox": web("https://example.com/docs", title="Docs page"),
        })
        self.assertEqual(got, (0, "https://example.com/docs"))

    def test_unlisted_browsers_are_still_browsers(self):
        # A Firefox variant uses the firefox watcher, not a fresher Chrome tab.
        got = self.run_with({
            "aw-watcher-window_h": window("Firefox Nightly"),
            "aw-watcher-web-firefox": web("https://github.com/o/r/pull/5", ago=60),
            "aw-watcher-web-chrome": web("https://github.com/o/r/pull/9", ago=1),
        })
        self.assertEqual(got, (0, "https://github.com/o/r/pull/5"))
        # A browser with no known watcher: its title, else an error, never another tab.
        code, out = self.run_with({
            "aw-watcher-window_h": window("Mullvad Browser"),
            "aw-watcher-web-chrome": web("https://github.com/o/r/pull/9", ago=1),
        })
        self.assertEqual(code, 1, out)
        title = "x · Pull Request #6 · o/r · GitHub"
        self.assertEqual(self.run_with({"aw-watcher-window_h": window("Orion", title=title)}), (0, "o/r#6"))
        # Channels of listed browsers keep their watchers (own, then chrome).
        for app, bucket in (("Microsoft Edge Beta", "aw-watcher-web-edge"), ("Brave Browser Nightly", "aw-watcher-web-chrome"),
                            ("Vivaldi Snapshot", "aw-watcher-web-chrome")):
            got = self.run_with({"aw-watcher-window_h": window(app), bucket: web("https://github.com/o/r/pull/8")})
            self.assertEqual(got, (0, "https://github.com/o/r/pull/8"), app)

    def test_names_only_contain_browser_words_are_not_browsers(self):
        for app in ("Ledger Live", "Knowledge Base", "Citizen", "Operator", "Search"):
            got = self.run_with({"aw-watcher-window_h": window(app),
                                 "aw-watcher-web-chrome": web("https://github.com/o/r/pull/9")})
            self.assertEqual(got, (0, "https://github.com/o/r/pull/9"), app)

    def test_title_ref_is_githubs_not_one_in_the_pr_title(self):
        title = "Fix Issue #7 · other/repo · Pull Request #12 · o/app · GitHub — Mozilla Firefox"
        self.assertEqual(self.run_with({"aw-watcher-window_h": window("Firefox", title=title)}), (0, "o/app#12"))

    def test_stale_window_watcher_is_not_trusted(self):
        meta, events = window("Google Chrome", title="Old · Pull Request #12 · old/repo · GitHub")
        meta["last_updated"] = stamp(3 * 86400)  # the window watcher stopped days ago
        got = self.run_with({
            "aw-watcher-window_h": (meta, events),
            "aw-watcher-web-firefox": web("https://github.com/o/r/pull/1", ago=1),
        })
        self.assertEqual(got, (0, "https://github.com/o/r/pull/1"))

    def test_failed_queries_print_one_line(self):
        meta, _ = window("Firefox")
        code, out = self.run_with({"aw-watcher-window_h": (meta, None)})  # events: 404
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("ActivityWatch query failed"), out)
        self.assertEqual(len(out.splitlines()), 1)

    def test_nothing_found_says_why(self):
        code, out = self.run_with({"aw-watcher-window_h": window("Ghostty")})
        self.assertEqual(code, 1)
        self.assertIn("no browser tab found", out)


if __name__ == "__main__":
    unittest.main()
