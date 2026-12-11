#!/bin/bash
# Raycast script command: jump to the tmux pane whose agent session touched a
# PR/issue (vtabs.py find). With no argument, the active tab of the browser you
# were last in (vtabs-find-url.py: ActivityWatch's web watcher, so no browser
# scripting or permission prompts; Chrome/Safari via AppleScript only when one
# of them was focused).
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
# @raycast.argument1 { "type": "text", "placeholder": "PR/issue (empty: browser tab)", "optional": true }
# @raycast.description Switch tmux to the agent session working on a GitHub PR/issue

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
here=$(dirname "$(readlink -f "$0")")

ref="$1"
if [ -z "$ref" ]; then
    ref=$(python3 "$here/vtabs-find-url.py") || { echo "$ref"; exit 1; }
fi

socket=$(tmux display -p '#{socket_path}' 2>/dev/null)
if [ -z "$socket" ]; then
    echo "no tmux server"
    exit 1
fi

out=$(python3 "$here/vtabs.py" "$socket" find "$ref")
status=$?
if [ $status -eq 0 ]; then
    open -a Ghostty
fi
echo "$out" | head -1
exit $status
