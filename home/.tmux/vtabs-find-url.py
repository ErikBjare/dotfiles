#!/usr/bin/env python3
"""The URL of the active tab in the browser you were last in (for vtabs-find.sh).

The browser is the newest app in ActivityWatch's window watcher that is not a
launcher (Raycast run from a hotkey is frontmost while this runs). Its tab
comes from that browser's web-watcher bucket on this host, which records the
active tab, so no browser scripting or permission prompt is needed. Chrome
and Safari without a web watcher fall back to AppleScript, only when that
browser was the one focused (so it is running: AppleScript would launch it).
A focused browser with no tab found is an error, never another browser's
tab. If the focused app is not a browser, the most recently updated local
web bucket is used.

Prints the URL, or a message and exits 1.
"""

import json
import os
from datetime import datetime, timezone
import socket
import subprocess
import sys
import urllib.request

AW = os.environ.get("AW_URL", "http://localhost:5600").rstrip("/")
LAUNCHERS = {"Raycast", "Alfred", "Spotlight", "loginwindow", "ScreenSaverEngine"}
# App name in the window watcher -> web-watcher bucket prefix.
BROWSERS = {
    "Firefox": "aw-watcher-web-firefox", "Firefox Developer Edition": "aw-watcher-web-firefox",
    "Google Chrome": "aw-watcher-web-chrome", "Chromium": "aw-watcher-web-chrome",
    "Brave Browser": "aw-watcher-web-brave", "Arc": "aw-watcher-web-arc",
    "Microsoft Edge": "aw-watcher-web-edge", "Vivaldi": "aw-watcher-web-vivaldi",
    "Safari": "aw-watcher-web-safari",
}
APPLESCRIPT = {
    "Google Chrome": 'tell application "Google Chrome" to get URL of active tab of front window',
    "Safari": 'tell application "Safari" to get URL of front document',
}
FRESH = 24 * 3600  # a web bucket not updated for this long is not this browser's


def get(path):
    with urllib.request.urlopen(AW + path, timeout=3) as r:
        return json.load(r)


def local(bucket_id, meta):
    """A bucket written on this machine (not synced from another)."""
    host = socket.gethostname().split(".")[0]
    return "synced-from" not in bucket_id and meta.get("hostname", "").split(".")[0] in (host, "unknown", "")


def main():
    """Every failure prints one line (Raycast shows stdout, not a traceback)."""
    try:
        return find()
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as e:
        print(f"ActivityWatch query failed at {AW}: {e}")
        return 1


def find():
    buckets = get("/api/0/buckets/")
    now = datetime.now(timezone.utc)

    def age(meta):
        stamp = meta.get("last_updated") or ""
        try:
            return (now - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).total_seconds()
        except ValueError:
            return float("inf")

    windows = [b for b, m in buckets.items() if m.get("type") == "currentwindow" and local(b, m)]
    app = ""
    for b in sorted(windows, key=lambda b: age(buckets[b]))[:1]:
        for event in get(f"/api/0/buckets/{b}/events?limit=10"):
            name = event.get("data", {}).get("app", "")
            if name and name not in LAUNCHERS:
                app = name
                break
    webs = {b: m for b, m in buckets.items() if m.get("type") == "web.tab.current" and local(b, m) and age(m) < FRESH}
    prefix = BROWSERS.get(app)
    chosen = [b for b in webs if prefix and (b == prefix or b.startswith(prefix + "_"))]
    if not chosen and app in APPLESCRIPT:
        try:
            out = subprocess.run(["osascript", "-e", APPLESCRIPT[app]], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            out = None  # no osascript, or the browser hung: fall back below
        if out and out.returncode == 0 and out.stdout.strip():
            print(out.stdout.strip())
            return 0
    if not chosen and app in BROWSERS:
        # Never another browser's tab: that would jump to the wrong PR.
        print(f"no tab for {app}: no recent ActivityWatch web watcher; pass the PR as an argument")
        return 1
    if not chosen:
        chosen = sorted(webs, key=lambda b: age(webs[b]))[:1]  # not a browser: the latest tab anywhere
    if not chosen:
        print(f"no browser tab found (focused app: {app or 'unknown'}, no recent ActivityWatch web watcher)")
        return 1
    events = get(f"/api/0/buckets/{min(chosen, key=lambda b: age(webs[b]))}/events?limit=1")
    url = events[0]["data"].get("url", "") if events else ""
    if not url:
        print("no browser tab found")
        return 1
    print(url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
