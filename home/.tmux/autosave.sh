#!/bin/sh
# Periodic tmux-resurrect save, owned by the tmux server itself.
#
# Replaces continuum's save trigger, which is a #() job in status-right and so
# stops silently whenever status-right is reset (theme.conf reload) while
# another tmux server runs (continuum then declines to re-add it), or while the
# status bar is hidden (prefix+b). That gap went unnoticed from 2026-11-04 to a
# crash on 2026-11-12. Continuum still handles restore-on-start.
#
# Started from master.conf with run-shell -b on every load; the @autosave-pid
# claim below keeps reloads from stacking loops. The loop exits with the server.
# The first save waits a full interval, so a fresh server can't overwrite the
# `last` save before continuum restores it.
#
# usage: autosave.sh SOCKET [INTERVAL_SECONDS]

socket=$1
interval=${2:-900}
[ -n "$socket" ] || exit 64
t() { tmux -S "$socket" "$@"; }

save_script="$HOME/.tmux/plugins/tmux-resurrect/scripts/save.sh"
resurrect_dir=$(t show -gqv @resurrect-dir)
resurrect_dir=${resurrect_dir:-$HOME/.tmux/resurrect}

# One loop per server, claimed in the server option @autosave-pid. A pidfile
# in $TMPDIR didn't hold: macOS deletes files there after ~3 days, so every
# later config reload started another loop (two ran from Dec 6 to Dec 12).
# The option lives exactly as long as the server. A loop also exits once it
# no longer holds the claim, so two loads racing to claim settle on one.
is_loop() { ps -o command= -p "$1" 2>/dev/null | grep -q 'autosave\.sh'; }
owner=$(t show -gqv @autosave-pid)
if [ -n "$owner" ] && [ "$owner" != $$ ] && is_loop "$owner"; then
    exit 0
fi
t set -g @autosave-pid $$ || exit 0
# Loads racing here both claim; the last write wins. Let it settle, and only
# the holder goes on (otherwise each would retire the other below).
sleep 1
[ "$(t show -gqv @autosave-pid)" = $$ ] || exit 0
# Holding the claim retires every other loop on this socket, including ones
# still running the pidfile version of this script, which never read it.
# (Not this loop, nor its own subshells: the `while` below is one, with the
# same command line.)
ps -axo pid=,ppid=,command= | while read -r pid ppid cmd; do
    [ "$pid" != $$ ] && [ "$ppid" != $$ ] || continue
    case "$cmd" in
    *autosave.sh\ "$socket"\ * | *autosave.sh\ "$socket") kill "$pid" 2>/dev/null ;;
    esac
done
# A slow racer may have written its claim after our check; it is gone now.
t set -g @autosave-pid $$

while sleep "$interval" && t has-session 2>/dev/null; do
    # Yield to a live loop holding the claim; take it back from a dead one,
    # so there is never a moment with no loop at all.
    owner=$(t show -gqv @autosave-pid)
    if [ "$owner" != $$ ]; then
        [ -n "$owner" ] && is_loop "$owner" && exit 0
        t set -g @autosave-pid $$
    fi
    # save.sh runs under this server: run-shell exports TMUX for us.
    "$save_script" quiet
    rc=$?
    if [ "$rc" -ne 0 ]; then
        t display-message -d 10000 "tmux autosave: save.sh failed (rc=$rc)"
        continue
    fi
    # Belt and braces: the `last` link must have moved within this round.
    if [ -z "$(find "$resurrect_dir/last" -mmin -2 2>/dev/null)" ]; then
        t display-message -d 10000 "tmux autosave: $resurrect_dir/last not updated"
    fi
done
