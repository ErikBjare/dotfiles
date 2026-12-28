#!/bin/bash

# Get the load averages
read one five fifteen rest < /proc/loadavg

# The limits of ~/.tmux/status-load.sh and SketchyBar's load.sh:
# from half the cores on yellow, from all of them on red.
get_load_color() {
    awk -v l="$1" -v n="$(nproc)" \
        'BEGIN { print (l >= n) ? "#FF0000" : (l >= n / 2) ? "#FFFF00" : "#00FF00" }'
}

# Get color based on 1-minute load average
color=$(get_load_color $one)

# Output for i3blocks
echo "⚖️ $one"
echo "⚖️ $one"
echo "$color"
