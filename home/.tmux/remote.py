#!/usr/bin/env python3
"""Links and screenshots across ssh panes (bound in remote.conf).

    remote.py SOCKET [-c CLIENT] COMMAND ...   (CLIENT: who asked, for messages
                                               and whether it is remote)
    remote.py SOCKET click PANE X Y      open the URL at a pane position
    remote.py SOCKET app-click PANE X Y URL
                                         open a link clicked once in an ssh
                                         pane, if the program there takes the
                                         mouse (Codex)
    remote.py SOCKET urls PANE           pick a URL from the pane (fzf), open it
    remote.py SOCKET open PANE URL       open URL as seen from PANE
    remote.py SOCKET paste-image PANE    clipboard image -> file where PANE runs,
                                         and type its path

A pane running ssh shows the remote host's screen, so its localhost is the
remote one: opening http://localhost:5173 from it first forwards that port
over ssh (the pane's own ssh options; the same local port if free), then
opens the forwarded URL here. A client attached over ssh (or from a phone)
gets the URL copied to its clipboard instead: a browser here is not theirs
(a remote localhost URL is not forwarded for it: the port would open here).
"""

import errno
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
STARTED = time.time()  # about when the click was: each runs its own process
import vtabs  # noqa: E402  (ssh target discovery and options, cache dir)

URL = re.compile(
    r"""https?://[^\s<>"'`]+"""
    # A bare loopback host:port, but not inside another URI (postgres://u@localhost:5432).
    r"""|(?<![\w@/:.])(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):\d+(?:/[^\s<>"'`]*)?"""
)
TRAILING = ".,;:!?)]}'\""  # sentence punctuation after a URL is not part of it
LOOPBACK = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]"}
FORWARD_WAIT = 8  # seconds for a new ssh forward to listen
REPEAT = 2  # seconds in which a second click on the same link is a double-click


def tmux(*args):
    return vtabs.tmux(*args)


CLIENT = ""  # the tmux client that asked (-c): run-shell -b has none of its own


def client_args(flag="-c"):
    return [flag, CLIENT] if CLIENT else []


def message(text):
    # Literal: the text holds URLs from arbitrary programs, and tmux expands
    # formats in a message (#(cmd) would run cmd here).
    tmux("display-message", *client_args(), text.replace("#", "##"))


# ---------------------------------------------------------------- finding URLs


def urls_in(text):
    """(start, end, url) for each URL in a line, trailing punctuation cut
    (a closing bracket stays when the URL opened one)."""
    found = []
    for m in URL.finditer(text):
        url, end = m.group(), m.end()
        while url and url[-1] in TRAILING:
            if url[-1] == ")" and url.count("(") >= url.count(")"):
                break
            if url[-1] == "]" and url.count("[") >= url.count("]"):
                break  # e.g. http://[::1]
            url, end = url[:-1], end - 1
        if url:
            found.append((m.start(), end, url))
    return found


def url_at(lines, row, col, width):
    """The URL under (row, col) of the visible screen, if any. `lines` are
    the logical lines (capture-pane -J: tmux joins only rows that really
    wrapped), so a URL may span rows but never runs into the next line.
    (Columns assume one cell per character: wide characters shift them.)"""
    top = 0  # the screen row each logical line starts on
    for line in lines:
        rows = max(1, -(-len(line) // width)) if width else 1
        if top <= row < top + rows:
            offset = (row - top) * width + col
            for start, end, url in urls_in(line):
                if start <= offset < end:
                    return url
            return None
        top += rows
    return None


def pane_lines(pane):
    """The visible screen as logical lines (wrapped rows joined)."""
    return tmux("capture-pane", "-p", "-J", "-t", pane).stdout.split("\n")


# ---------------------------------------------------------------- where a pane runs


class Unsupported(Exception):
    """The pane runs on another host we cannot reach (mosh)."""


def pane_remote(pane):
    """(host, conn) when the pane runs ssh, else None (a local pane).
    Raises Unsupported for mosh: no port forwarding or file transfer."""
    fmt = "#{pane_pid}\t#{pane_current_command}"
    pid, _, cmd = tmux("display-message", "-p", "-t", pane, fmt).stdout.strip().partition("\t")
    if cmd in vtabs.SSH_COMMANDS and cmd != "ssh":
        raise Unsupported(f"{cmd} pane: no forwarding or upload, only ssh")
    if cmd != "ssh":
        return None
    found = vtabs.ssh_children([{"pane_pid": pid, "pane_current_command": cmd}])
    if pid not in found:  # never guess "local" for a pane that runs ssh
        raise Unsupported("can't tell where this ssh pane connects")
    return found[pid]


def client_is_remote():
    """Whether the client using this pane reached tmux over ssh (or mosh):
    its process descends from sshd/mosh-server. Then a browser here is not
    the user's."""
    pid = tmux("display-message", *client_args(), "-p", "#{client_pid}").stdout.strip()
    table = subprocess.run(
        ["ps", "-ax", "-o", "pid=,ppid=,comm="], capture_output=True, text=True
    ).stdout
    parent, name = {}, {}
    for line in table.splitlines():
        fields = line.split(None, 2)
        if len(fields) == 3:
            parent[fields[0]], name[fields[0]] = fields[1], os.path.basename(fields[2])
    seen = set()
    while pid and pid not in seen and pid in parent:
        seen.add(pid)
        if name[pid].startswith(("sshd", "mosh-server")):
            return True
        pid = parent[pid]
    return False


# ---------------------------------------------------------------- forwards


def free(port):
    """Free on both loopbacks: a browser may resolve localhost to ::1 first,
    and a local server there (e.g. Vite) would shadow the forward."""
    for family, addr in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            s = socket.socket(family)
        except OSError:
            continue  # no IPv6
        with s:
            try:
                s.bind((addr, port))
            except OSError as e:
                if family == socket.AF_INET6 and e.errno == errno.EADDRNOTAVAIL:
                    continue
                return False
    return True


def listening(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def ours(entry):
    """Whether the recorded forward process still is our ssh (pids get
    reused, and forwards.json outlives reboots)."""
    command = subprocess.run(
        # -ww: BSD ps cuts lines to 79 columns without a terminal.
        ["ps", "-ww", "-o", "command=", "-p", str(entry["pid"])], capture_output=True, text=True
    ).stdout
    return command.startswith("ssh ") and f"localhost:{entry['lport']}:" in command


def forwards_path():
    return vtabs.cache_dir() / "forwards.json"


def load_forwards():
    try:
        return json.loads(forwards_path().read_text())
    except (OSError, ValueError):
        return {}


def forward_host(rhost):
    return f"[{rhost}]" if ":" in rhost else rhost


def forward(host, conn, rhost, rport):
    """Local port forwarding to rhost:rport on the remote side; an existing
    forward of ours is reused. Raises RuntimeError when ssh fails. One run
    at a time (a lock): overlapping clicks would start rival ssh forwards."""
    vtabs.cache_dir().mkdir(parents=True, exist_ok=True)
    with open(vtabs.cache_dir() / "forwards.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _forward(host, conn, rhost, rport)


def _forward(host, conn, rhost, rport):
    key = f"{vtabs.conn_key(host, conn)}|{rhost}|{rport}"
    table = load_forwards()
    entry = table.get(key)
    if entry and ours(entry):
        if listening(entry["lport"]):
            return entry["lport"]
        try:  # wedged: replace it, don't leave it holding its port
            os.kill(entry["pid"], 15)
        except OSError:
            pass
    lport = rport if rport >= 1024 and free(rport) else 0
    while not lport:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            lport = s.getsockname()[1]
        lport = lport if free(lport) else 0
    argv = [
        "ssh", "-N",
        # localhost: both loopbacks (see free()); an IPv6 host needs brackets.
        "-L", f"localhost:{lport}:{forward_host(rhost)}:{rport}",
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
        "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
        "-o", "RemoteCommand=none", "-o", "RequestTTY=no",
        # Its own connection: a shared ControlMaster exits with its last
        # session and would take the forward with it.
        "-o", "ControlMaster=no", "-o", "ControlPath=none",
        *conn,
    ]  # fmt: skip
    proc = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE, start_new_session=True,
    )  # fmt: skip
    deadline = time.monotonic() + FORWARD_WAIT
    while not listening(lport):
        if proc.poll() is not None:
            err = proc.stderr.read().decode(errors="replace").strip().splitlines()
            raise RuntimeError(err[-1] if err else f"ssh exited {proc.returncode}")
        if time.monotonic() > deadline:
            proc.kill()
            raise RuntimeError("ssh forward timed out")
        time.sleep(0.1)
    proc.stderr.close()
    table = {k: v for k, v in load_forwards().items() if ours(v)}
    table[key] = {"pid": proc.pid, "lport": lport, "host": host, "rport": rport}
    vtabs.cache_dir().mkdir(parents=True, exist_ok=True)
    tmp = forwards_path().with_suffix(f".{os.getpid()}")
    tmp.write_text(json.dumps(table, indent=1))
    os.replace(tmp, forwards_path())
    return lport


# ---------------------------------------------------------------- opening


def normalize(url):
    """A bare localhost:5173/x gets a scheme."""
    if not re.match(r"^[a-z][a-z0-9+.-]*://", url):
        url = "http://" + url
    return url


def local_url(url, remote):
    """(url to open here, (rhost, rport) to forward or None)."""
    url = normalize(url)
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if not remote or host not in LOOPBACK or parts.scheme not in ("http", "https", "ws", "wss"):
        return url, None
    rport = parts.port or (443 if parts.scheme in ("https", "wss") else 80)
    # The remote sshd resolves "localhost" and tries ::1 and 127.0.0.1: a
    # server there may listen on either (e.g. Vite on ::1 only).
    rhost = "localhost" if host in ("0.0.0.0", "localhost") else host.strip("[]")
    return url, (rhost, rport)


def rewrite_port(url, lport):
    parts = urllib.parse.urlsplit(url)
    netloc = f"localhost:{lport}"
    if parts.username or parts.password:
        netloc = parts.netloc.rsplit("@", 1)[0] + "@" + netloc
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc))


def open_url(pane, url):
    try:
        url = normalize(url)
        # Only web links: an OSC 8 target can differ from its text, and other
        # schemes (file://, app handlers) would launch things on this machine.
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            message(f"not opening {url[:60]}: only http(s) links")
            return
        remote = None
        if urllib.parse.urlsplit(url).hostname in LOOPBACK:
            try:
                remote = pane_remote(pane)  # slow (ps), and only matters here
            except Unsupported as e:
                message(str(e))  # its localhost is not ours
                return
        url, target = local_url(url, remote)
    except ValueError as e:  # e.g. localhost:${PORT}, a broken [::1
        message(f"not a usable URL: {url[:60]} ({e})")
        return
    away = client_is_remote()
    if target and away:
        # A forward would listen on this host, not on the client's device.
        tmux("set-buffer", "-w", *client_args("-t"), url)
        message(f"copied {url}: it is on {remote[0]}, not forwarded to your device")
        return
    if target:
        host, conn = remote
        try:
            lport = forward(host, conn, *target)
        except RuntimeError as e:
            message(f"forward {host}:{target[1]} failed: {e}")
            return
        url = rewrite_port(url, lport)
        note = f" (forwarded {host}:{target[1]})"
    else:
        note = ""
    if away:
        tmux("set-buffer", "-w", *client_args("-t"), url)  # its clipboard (OSC 52)
        message(f"copied {url}{note}")
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen(
        [opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
    )  # fmt: skip
    message(f"opened {url}{note}")


def takes_mouse(pane, x, y):
    """Whether the remote program at (x, y) of an ssh pane takes the mouse.
    The pane's own flag can't tell: a remote tmux takes the mouse for all its
    panes. Only a clear no counts: without a remote tmux in the title, or an
    answer from it, the flag stands."""
    title = tmux("display-message", "-p", "-t", pane, "#{pane_title}").stdout.strip()
    session = vtabs.remote_session(title)
    try:
        remote = pane_remote(pane)
    except Unsupported:
        remote = None
    if not session or not remote:
        return True
    fmt = (
        "#{pane_left} #{pane_right} #{pane_top} #{pane_bottom}"
        " #{?pane_in_mode,0,#{mouse_any_flag}}"  # in copy mode a click is tmux's
        " #{status} #{status-position}"
    )
    shown = "#{||:#{pane_active},#{!=:#{window_zoomed_flag},1}}"  # not behind a zoomed pane
    query = (
        f"tmux list-panes -t {shlex.quote(f'={session}:')}"
        f" -f {shlex.quote(shown)} -F {shlex.quote(fmt)}"
    )
    try:
        out = subprocess.run(
            vtabs.ssh_command(remote[1], query), stdin=subprocess.DEVNULL,
            # No pipe: a ControlMaster started here would hold it open.
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=5,
        ).stdout  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return True
    rows = [line.split() for line in out.splitlines()]
    rows = [r for r in rows if len(r) == 7]
    for left, right, top, bottom, mouse, status, position in rows:
        # A status line on top (one row, or "2" to "5") pushes the panes down.
        above = 0 if position != "top" or status == "off" else 1 if status == "on" else int(status)
        if int(left) <= x <= int(right) and int(top) <= y - above <= int(bottom):
            return mouse == "1"
    return not rows  # on a border or the status line: not a program's link


def repeated(pane, url):
    """Whether this link was just opened: a double-click is two single clicks
    and a double-click, each its own process. Compares when they started, in
    any order: an ssh query can hold the first one back for seconds."""
    vtabs.cache_dir().mkdir(parents=True, exist_ok=True)
    with open(vtabs.cache_dir() / "clicked", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        when, _, last = f.read().partition(" ")
        # Hashed: a clicked URL can hold a login code.
        this = hashlib.sha1(f"{pane} {url}".encode()).hexdigest()
        if last == this and abs(STARTED - float(when)) < REPEAT:
            return True
        f.seek(0)
        f.truncate()
        f.write(f"{STARTED} {this}")
    return False


def app_click(pane, x, y, link):
    """A single click on a hyperlink in an ssh pane. Codex opens links on a
    click itself, which over ssh starts a browser on the remote host: open it
    here. Programs that leave the mouse to tmux keep the plain click."""
    if re.match(r"https?://", link) and takes_mouse(pane, int(x), int(y)) and not repeated(pane, link):
        open_url(pane, link)


def click(pane, x, y, link=""):
    """A double-click at (x, y): open the hyperlink there (OSC 8, e.g. from
    Claude Code), else the URL in the text, else copy the word as a
    double-click does (remote.conf sends full-width rows here too: they may
    be part of a wrapped URL)."""
    width = int(tmux("display-message", "-p", "-t", pane, "#{pane_width}").stdout.strip() or 0)
    if link and not re.match(r"https?://", link):
        link = ""  # e.g. Claude Code's file:// paths: a double-click copies them
    url = link or url_at(pane_lines(pane), int(y), int(x), width)
    if url:
        if not repeated(pane, url):  # app_click may have opened it
            open_url(pane, url)
    else:
        copy_word(pane, int(x), int(y))


def copy_word(pane, x, y):
    """tmux's own double-click: select the word at (x, y) and copy it."""
    # top-line puts the cursor at column 0 of the top screen row (start-of-line
    # would follow a wrapped line up into the history).
    args = ["copy-mode", "-H", "-t", pane, ";", "send-keys", "-t", pane, "-X", "top-line", ";"]
    if y:
        args += ["send-keys", "-t", pane, "-N", str(y), "-X", "cursor-down", ";"]
    if x:
        args += ["send-keys", "-t", pane, "-N", str(x), "-X", "cursor-right", ";"]
    args += ["send-keys", "-t", pane, "-X", "select-word"]
    tmux(*args)
    time.sleep(0.3)
    tmux("send-keys", "-t", pane, "-X", "copy-pipe-and-cancel")


def urls(pane):
    """Pick one of the pane's URLs (newest first) in fzf; runs in a popup."""
    lines = tmux("capture-pane", "-p", "-J", "-S", "-2000", "-t", pane).stdout.splitlines()
    seen, items = set(), []
    for line in reversed(lines):
        for _, _, url in reversed(urls_in(line)):
            if url not in seen:
                seen.add(url)
                items.append(url)
    if not items:
        message("no URLs in this pane")
        return
    if not shutil.which("fzf"):
        message("prefix+u needs fzf; double-click a URL instead")
        return
    pick = subprocess.run(
        ["fzf", "--no-sort", "--prompt", "open> "], input="\n".join(items),
        stdout=subprocess.PIPE, text=True,
    ).stdout.strip()  # fmt: skip
    if pick:
        open_url(pane, pick)


# ---------------------------------------------------------------- screenshots


def clipboard_png(dest):
    """Write the clipboard's image to dest (PNG); False if it holds none."""
    if sys.platform == "darwin":
        script = (  # the path comes in as an argument: no quoting to get wrong
            "on run argv\n"
            "  try\n"
            "    set png to (the clipboard as «class PNGf»)\n"
            "  on error\n"
            "    return \"none\"\n"
            "  end try\n"
            "  set f to open for access POSIX file (item 1 of argv) with write permission\n"
            "  set eof f to 0\n"
            "  write png to f\n"
            "  close access f\n"
            "  return \"ok\"\n"
            "end run"
        )
        out = subprocess.run(
            ["osascript", "-e", script, str(dest)], capture_output=True, text=True
        ).stdout
        return out.strip() == "ok"
    for argv in (["wl-paste", "-t", "image/png"], ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"]):
        try:
            data = subprocess.run(argv, capture_output=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        if data.startswith(b"\x89PNG"):
            dest.write_bytes(data)
            return True
    return False


def upload(conn, path):
    """Copy a local file to the remote cache dir over the pane's ssh; its
    remote path. Through sh: the login shell may be fish."""
    script = (
        'd="${XDG_CACHE_HOME:-$HOME/.cache}/pasted" && mkdir -p "$d" && '
        f'cat > "$d/{path.name}" && printf %s "$d/{path.name}"'
    )
    with open(path, "rb") as data:
        try:
            done = subprocess.run(
                vtabs.ssh_command(conn, "sh -c " + shlex.quote(script)),
                stdin=data, capture_output=True, timeout=60,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            raise RuntimeError("timed out") from None
    out = done.stdout.decode(errors="replace").strip()
    if done.returncode or not out:
        raise RuntimeError(done.stderr.decode(errors="replace").strip()[-80:] or "no path")
    return out


def paste_image(pane):
    """Save the clipboard image where the pane runs (over its ssh when it
    runs ssh) and type the file's path into the pane, e.g. for an agent."""
    name = time.strftime("paste-%Y%m%d-%H%M%S") + f"-{os.getpid()}.png"  # unique per paste
    local = vtabs.cache_dir() / "pasted"
    local.mkdir(parents=True, exist_ok=True)
    path = local / name
    if not clipboard_png(path):
        message("no image on the clipboard")
        return
    try:
        remote = pane_remote(pane)
    except Unsupported as e:
        path.unlink(missing_ok=True)
        message(str(e))
        return
    if remote:
        host, conn = remote
        try:
            typed = upload(conn, path)
        except RuntimeError as e:
            message(f"upload to {host} failed: {e}")
            return
        finally:
            path.unlink(missing_ok=True)
    else:
        typed = str(path)
    tmux("send-keys", "-t", pane, "-l", shlex.quote(typed) + " ")
    message(f"pasted image as {typed}" + (f" on {remote[0]}" if remote else ""))


def main(argv):
    if len(argv) < 4:
        raise SystemExit(__doc__)
    global CLIENT
    vtabs.SOCKET = argv[1] if argv[1] != "-" else os.environ.get("TMUX", "").split(",", 1)[0]
    rest = argv[2:]
    if rest[:1] == ["-c"] and len(rest) > 2:
        CLIENT, rest = rest[1], rest[2:]
    command, args = rest[0], rest[1:]
    commands = {
        "click": click, "app-click": app_click, "urls": urls, "open": open_url,
        "paste-image": paste_image,
    }  # fmt: skip
    if command not in commands:
        raise SystemExit(__doc__)
    commands[command](*args)


if __name__ == "__main__":
    main(sys.argv)
