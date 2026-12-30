#!/bin/bash
# Update the item that a timed script runs for: set.sh label="..." icon.color=...
# Gives up after 3 seconds. While the display is off, SketchyBar takes about a second
# per update, and `sketchybar --set` waits for its turn without end. The clock alone
# then left 2,000 waiting processes in three hours, close to macOS's limit per user.
exec perl -e 'alarm 3; exec @ARGV' sketchybar --set "$NAME" "$@"
