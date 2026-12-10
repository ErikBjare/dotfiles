#!/bin/bash
# 1/5/15-min load averages. Same thresholds as ~/.tmux/status-load.sh:
# 1-min load >= 50% of cores -> yellow, >= 100% -> red.

# "{ 1.93 2.07 2.20 }"
read -r _ L1 L5 L15 _ <<<"$(sysctl -n vm.loadavg)"
NCPU=$(sysctl -n hw.ncpu)

case $(awk -v l="$L1" -v n="$NCPU" 'BEGIN{print (l>=n)?2:(l>=n/2)?1:0}') in
  2) COLOR=0xffff5555 ;;
  1) COLOR=0xffffff00 ;;
  *) COLOR=0xffffffff ;;
esac

sketchybar --set "$NAME" label="$L1 $L5 $L15" icon.color="$COLOR" label.color="$COLOR"
