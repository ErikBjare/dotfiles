#!/usr/bin/env python3
"""Restore the last tmux-resurrect save when the tmux server starts.

Replaces continuum's restore. That one runs last in the plugin loader and only
within seconds of the server's start, so a single tmux call that never gets an
answer cancels it for good: on 2026-12-31 a `tmux show-option` hung at boot
(load 34) and no window came back. Here every call has a timeout, tmux clients
stuck under the plugin scripts are ended, and the result is checked against the
save and tried once more if windows are missing.

Started from master.conf with run-shell -b. Does nothing on a config reload, on
a server with another socket name than `default` (tmux -L scratch), without
`@restore-on-start on`, or while ~/tmux_no_auto_restore exists.
Log: ~/.local/state/tmux/restore-on-start.log

usage: restore-on-start.py SOCKET SERVER_PID SERVER_START
"""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
RESTORE = HOME / ".tmux/plugins/tmux-resurrect/scripts/restore.sh"
HALT = HOME / "tmux_no_auto_restore"  # continuum's own off switch
TMUX_BIN = shutil.which("tmux") or "/opt/homebrew/bin/tmux"
PLUGIN_SCRIPTS = ("/plugins/tpm/", "/tmux-continuum/", "/tmux-resurrect/")
FRESH = 300  # a server older than this is reloading its config, not starting
STUCK = 20  # seconds; these scripts' tmux calls take milliseconds
PLUGINS_WAIT = 45
RESTORE_WAIT = 300
PATIENT = 12  # tries of 5 s, for the answers everything else depends on


def log(text):
    state = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state", "tmux")
    state.mkdir(parents=True, exist_ok=True)
    with open(state / "restore-on-start.log", "a") as f:
        f.write(f"{time.strftime('%F %T')} {text}\n")


def tmux(sock, *args, tries=3):
    """The output, or None if tmux never answered: not the same as nothing."""
    for _ in range(tries):
        try:
            return subprocess.run(
                [TMUX_BIN, "-S", sock, *args], capture_output=True, text=True, timeout=5
            ).stdout.rstrip("\n")
        except subprocess.TimeoutExpired:
            log(f"no answer in 5 s: tmux {args[0]}")
    return None


def seconds(etime):
    """ps etime ([[dd-]hh:]mm:ss) in seconds."""
    days, _, clock = etime.rpartition("-")
    total = 0
    for part in clock.split(":"):
        total = total * 60 + int(part)
    return total + int(days or 0) * 86400


def plugin_processes(server_pid, restore_pid=None):
    """(pids of plugin scripts under this server, plus our own restore; [(pid,
    args)] of tmux clients stuck under them)."""
    out = subprocess.run(
        ["ps", "-axo", "pid=,ppid=,etime=,command="], capture_output=True, text=True
    ).stdout
    procs = {}
    for line in out.splitlines():
        pid, ppid, etime, *command = line.split(None, 3)
        procs[int(pid)] = (int(ppid), seconds(etime), command[0] if command else "")

    def ancestors(pid):
        seen = set()
        while pid in procs and pid not in seen:
            seen.add(pid)
            yield pid
            pid = procs[pid][0]

    scripts = {
        pid for pid, (_, _, cmd) in procs.items()
        if pid == restore_pid
        or any(s in cmd for s in PLUGIN_SCRIPTS) and server_pid in ancestors(pid)
    }
    stuck = [
        (pid, cmd) for pid, (ppid, age, cmd) in procs.items()
        if age >= STUCK and os.path.basename(cmd.split(" ")[0]) == "tmux"
        and scripts & set(ancestors(ppid))
    ]
    return scripts, stuck


def end_stuck(server_pid, restore_pid=None):
    scripts, stuck = plugin_processes(server_pid, restore_pid)
    for pid, cmd in stuck:
        log(f"ending stuck client {pid}: {cmd}")
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    return scripts


def finish_plugins(server_pid):
    """Wait for the plugin loader to finish, and get it unstuck if it hangs."""
    deadline = time.time() + PLUGINS_WAIT
    while end_stuck(server_pid) and time.time() < deadline:
        time.sleep(1)


def saved_windows(save):
    rows = (line.split("\t") for line in Path(save).read_text(errors="replace").splitlines())
    return {(r[1], r[2]) for r in rows if r[0] == "window" and len(r) > 2}


def missing_windows(sock, save):
    """Windows of the save that tmux doesn't have, or None if it doesn't say."""
    now = tmux(sock, "list-windows", "-a", "-F", "#{session_name}\t#{window_index}", tries=PATIENT)
    if now is None:
        return None
    return saved_windows(save) - {tuple(line.split("\t")) for line in now.splitlines()}


def run_restore(sock, server_pid):
    env = dict(os.environ, TMUX=f"{sock},{server_pid},0")
    # A child of this server's run-shell job, in its own group so that a
    # timeout also ends resurrect's spinner.
    proc = subprocess.Popen(
        ["bash", str(RESTORE)], env=env, start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + RESTORE_WAIT
    while proc.poll() is None:
        if time.time() > deadline:
            log(f"restore.sh still running after {RESTORE_WAIT} s, ending it")
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait()
            # restore.sh runs this at its end. Skipped, it would leave what the
            # pre-restore hook did in place: sidebars suspended for good.
            hook = tmux(sock, "show", "-gqv", "@resurrect-hook-post-restore-all")
            if hook:
                subprocess.run(["sh", "-c", hook], env=env, stdin=subprocess.DEVNULL, timeout=60)
            break
        time.sleep(1)
        end_stuck(server_pid, proc.pid)


def main(sock, server_pid, server_start):
    server_pid = int(server_pid)
    if os.path.basename(sock) != "default" or time.time() - int(server_start) > FRESH:
        return
    wanted = tmux(sock, "show", "-gqv", "@restore-on-start", tries=PATIENT)
    if wanted is None:
        log("tmux doesn't answer: nothing restored")
    if wanted != "on" or HALT.exists():
        return
    if tmux(sock, "show", "-gqv", "@restore-on-start-ran"):
        return
    tmux(sock, "set", "-g", "@restore-on-start-ran", str(int(time.time())))
    rdir = tmux(sock, "show", "-gqv", "@resurrect-dir") or str(HOME / ".tmux/resurrect")
    last = Path(os.path.expanduser(os.path.expandvars(rdir)), "last")
    if not RESTORE.exists() or not last.exists() or not saved_windows(last):
        log(f"nothing to restore ({last})")
        return
    save = last.resolve()

    time.sleep(1)
    finish_plugins(server_pid)

    total = len(saved_windows(save))
    log(f"restoring {total} windows from {save}")
    for _ in range(2):
        run_restore(sock, server_pid)
        missing = missing_windows(sock, save)
        if not missing:  # all back, or no answer: don't restore on top of it
            break
        log("missing: " + " ".join(sorted(":".join(w) for w in missing)))
    if missing is None:
        log("tmux doesn't answer: can't tell which windows are back")
        text = f"tmux restore: could not check the {total} windows, save: {save}"
    else:
        log(f"{total - len(missing)} of {total} windows are back")
    if missing:
        text = f"tmux restore: {len(missing)} of {total} windows are missing, save: {save}"
    elif missing is not None:
        text = f"tmux: all {total} windows are back. Agents: tmux-resume-agents"
    tmux(sock, "display-message", "-d", "10000", text)
    finish_plugins(server_pid)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
