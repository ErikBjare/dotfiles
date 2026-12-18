#!/bin/bash
# vtabs.py sessions/jump for callers outside tmux (the Raycast "Agent
# Sessions" extension, voice shortcuts): finds the tmux server and, after a
# successful jump, brings the terminal forward ($VTABS_TERMINAL_APP, default
# Ghostty).
#   vtabs-sessions.sh sessions --json --all
#   vtabs-sessions.sh sessions --query "vtabs lag" --jump
#   vtabs-sessions.sh jump '$0:@118' %818
#   vtabs-sessions.sh topic codex "Parser benchmarks"    (inside that pane)
#   vtabs-sessions.sh topic claude --clear %42           (explicit target)
# Topics change sidebar and search labels. Native renames take precedence.
# The original title remains searchable. No transcript or terminal title edits.
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
here=$(dirname "$(readlink -f "$0")")

socket=$(tmux display -p '#{socket_path}' 2>/dev/null)
if [ -z "$socket" ]; then
    echo "no tmux server"
    exit 1
fi

python3 "$here/vtabs.py" "$socket" "$@"
status=$?
if [ $status -eq 0 ] && { [ "$1" = jump ] || printf '%s\n' "$@" | grep -qx -- --jump; }; then
    open -a "${VTABS_TERMINAL_APP:-Ghostty}"
fi
exit $status
