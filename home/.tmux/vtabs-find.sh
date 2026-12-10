#!/bin/bash
# Raycast script command: jump to the tmux pane whose agent session touched a
# PR/issue (vtabs.py find). With no argument, the front Chrome tab's URL.
# Install: symlink into a Raycast script-commands directory, e.g.
#   ln -s ~/.tmux/vtabs-find.sh ~/Programming/raycast-scripts/
#
# Required parameters:
# @raycast.schemaVersion 1
# @raycast.title Jump to Agent Session
# @raycast.mode compact
#
# Optional parameters:
# @raycast.icon 🧭
# @raycast.packageName tmux
# @raycast.argument1 { "type": "text", "placeholder": "PR/issue (empty: Chrome tab)", "optional": true }
# @raycast.description Switch tmux to the agent session working on a GitHub PR/issue

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

ref="$1"
if [ -z "$ref" ]; then
    ref=$(osascript -e 'tell application "Google Chrome" to get URL of active tab of front window' 2>/dev/null)
fi
if [ -z "$ref" ]; then
    echo "no PR/issue given and no Chrome tab"
    exit 1
fi

socket=$(tmux display -p '#{socket_path}' 2>/dev/null)
if [ -z "$socket" ]; then
    echo "no tmux server"
    exit 1
fi

out=$(python3 "$(dirname "$(readlink -f "$0")")/vtabs.py" "$socket" find "$ref")
status=$?
if [ $status -eq 0 ]; then
    open -a Ghostty
fi
echo "$out" | head -1
exit $status
