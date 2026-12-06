#!/bin/sh
# Popup body for prefix+P (process-tree.conf): the process tree under a pane's
# shell (argument: its pane id), with the pane's foreground job highlighted.
pane=$1
root=$(tmux display-message -p -t "$pane" '#{pane_pid}')
title=$(tmux display-message -p -t "$pane" '#{session_name}:#{window_index}.#{pane_index} #{pane_current_command}')
script="$HOME/.tmux/plugins/rex-process-tree/process_tree.py"
if [ ! -f "$script" ]; then
    echo "Process tree is not installed. Run:"
    echo "  git -C ~/dotfiles submodule update --init home/.tmux/plugins/rex-process-tree"
    read -r _
    exit 1
fi
# The terminal's foreground process group: what is running in the pane now.
fg=$(ps -o tpgid= -p "$root" 2>/dev/null | tr -d ' ')
case $fg in '' | -* | *[!0-9]*) fg=0 ;; esac
# -I: the popup starts in the pane's directory; never import from it.
exec python3 -I "$script" --root-pid "$root" --fg-pid "$fg" --home "$HOME" \
    --bg-color '#121212' --title "$title"
