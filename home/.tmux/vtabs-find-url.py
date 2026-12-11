#!/usr/bin/env python3
"""The URL of the active tab in the browser you were last in (for vtabs-find.sh).

A GitHub PR/issue in the focused browser window's title (from ActivityWatch's
window watcher) is used directly. Otherwise the browser is the newest app in ActivityWatch's window watcher that is not a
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
import re
from datetime import datetime, timezone
import socket
import subprocess
import sys
import urllib.request

AW = os.environ.get("AW_URL", "http://localhost:5600").rstrip("/")
LAUNCHERS = {"Raycast", "Alfred", "Spotlight", "loginwindow", "ScreenSaverEngine"}
# App name in the window watcher -> web-watcher bucket prefixes. The extension
# names most Chromium browsers "chrome" (its UA fallback), so they accept both.
CHROME = "aw-watcher-web-chrome"
BROWSERS = {
    "Firefox": ("aw-watcher-web-firefox",), "Firefox Developer Edition": ("aw-watcher-web-firefox",),
    "Google Chrome": (CHROME,), "Chromium": (CHROME,),
    "Brave Browser": ("aw-watcher-web-brave", CHROME), "Arc": ("aw-watcher-web-arc", CHROME),
    "Microsoft Edge": ("aw-watcher-web-edge", CHROME), "Vivaldi": ("aw-watcher-web-vivaldi", CHROME),
    "Safari": ("aw-watcher-web-safari",),
}
# Browsers not listed, by name family: variants (Nightly, Canary, Developer
# Edition, Technology Preview) and forks use their engine's watcher name; any
# other browser-looking app has none, but still never gets another one's tab.
FAMILIES = (
    (re.compile(r"\b(?:Firefox|Zen|LibreWolf|Floorp|Waterfox)\b", re.I), ("aw-watcher-web-firefox",)),
    (re.compile(r"\b(?:Chrome|Chromium|Opera|Thorium)\b", re.I), (CHROME,)),
    (re.compile(r"\b(?:Safari|Orion)\b", re.I), ("aw-watcher-web-safari",)),
    (re.compile(r"\bEdge\b", re.I), ("aw-watcher-web-edge", CHROME)),
    (re.compile(r"\bBrave\b", re.I), ("aw-watcher-web-brave", CHROME)),
    (re.compile(r"\bVivaldi\b", re.I), ("aw-watcher-web-vivaldi", CHROME)),
    (re.compile(r"\bArc\b", re.I), ("aw-watcher-web-arc", CHROME)),
    (re.compile(r"\b(?:Browser|Nightly|Canary)\b", re.I), ()),
)


def browser_prefixes(app):
    """Web-watcher bucket prefixes for a focused app, () for a browser with no
    known watcher, None for an app that is not a browser."""
    if app in BROWSERS:
        return BROWSERS[app]
    for pattern, prefixes in FAMILIES:
        if pattern.search(app):
            return prefixes
    return None


# GitHub page titles name the PR/issue: "... · Pull Request #12 · owner/repo · GitHub".
GITHUB_TITLE = re.compile(r"\b(?:Pull Request|Issue) #(\d+) · ([\w.-]+/[\w.-]+)")
APPLESCRIPT = {
    "Google Chrome": 'tell application "Google Chrome" to get URL of active tab of front window',
    "Safari": 'tell application "Safari" to get URL of front document',
}
FRESH = 24 * 3600  # a web bucket not updated for this long is not this browser's
WINDOW_FRESH = 300  # the window watcher polls every second; older means it stopped


# A local aw-server: never through an http_proxy from the environment.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get(path):
    with OPENER.open(AW + path, timeout=3) as r:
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

    windows = [b for b, m in buckets.items()
               if m.get("type") == "currentwindow" and local(b, m) and age(m) < WINDOW_FRESH]
    app = title = ""
    for b in sorted(windows, key=lambda b: age(buckets[b]))[:1]:
        for event in get(f"/api/0/buckets/{b}/events?limit=10"):
            name = event.get("data", {}).get("app", "")
            if name and name not in LAUNCHERS:
                app, title = name, event["data"].get("title", "")
                break
    # The focused window's own title is the surest source: it is that window,
    # in any browser, with no web watcher or scripting.
    prefixes = browser_prefixes(app)
    is_browser = prefixes is not None
    # GitHub's own "· Pull Request #N · owner/repo" comes after the PR's title,
    # which may itself mention other refs: the last match is the page.
    matches = GITHUB_TITLE.findall(title) if is_browser else []
    if matches:
        number, repo = matches[-1]
        print(f"{repo}#{number}")
        return 0
    webs = {b: m for b, m in buckets.items() if m.get("type") == "web.tab.current" and local(b, m) and age(m) < FRESH}
    # The browser's own bucket first; the shared "chrome" name only if it has
    # none (a running Chrome heartbeats it too, often more recently).
    chosen = []
    for prefix in prefixes or ():
        chosen = [b for b in webs if b == prefix or b.startswith(prefix + "_")]
        if chosen:
            break
    if not chosen and app in APPLESCRIPT:
        try:
            out = subprocess.run(["osascript", "-e", APPLESCRIPT[app]], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            out = None  # no osascript, or the browser hung: fall back below
        if out and out.returncode == 0 and out.stdout.strip():
            print(out.stdout.strip())
            return 0
    if not chosen and is_browser:
        # Never another browser's tab: that would jump to the wrong PR.
        print(f"no tab for {app}: no recent ActivityWatch web watcher; pass the PR as an argument")
        return 1
    if not chosen:
        chosen = sorted(webs, key=lambda b: age(webs[b]))[:1]  # not a browser: the latest tab anywhere
    if not chosen:
        print(f"no browser tab found (focused app: {app or 'unknown'}, no recent ActivityWatch web watcher)")
        return 1
    events = get(f"/api/0/buckets/{min(chosen, key=lambda b: age(webs[b]))}/events?limit=1")
    data = events[0]["data"] if events else {}
    url = data.get("url", "")
    if not url:
        print("no browser tab found")
        return 1
    # The extension does not notice switching between windows of one browser:
    # its last tab may be another window's. Refuse a tab the window disagrees with.
    # Without window titles (aw-watcher-window lacking Screen Recording) this
    # cannot be checked; the tab is then trusted rather than always failing.
    tab_title = data.get("title", "")
    if is_browser and title and tab_title and tab_title not in title:
        print(f"the {app} window in front is not the tab ActivityWatch saw last; pass the PR as an argument")
        return 1
    print(url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
