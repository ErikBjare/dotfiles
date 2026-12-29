#!/bin/bash
# Memory available + macOS pressure level. Same signal as ~/.tmux/status-mem.sh:
# level 2 = warn -> yellow, 4 = critical -> red. (memorystatus_level is the
# "free percentage" that `memory_pressure -Q` prints, without the slow command.)

{ read -r FREE; read -r LEVEL; } < <(sysctl -n kern.memorystatus_level kern.memorystatus_vm_pressure_level)

case $LEVEL in
  4) COLOR=0xffff5555 ;;
  2) COLOR=0xffffff00 ;;
  *) COLOR=0xffffffff ;;
esac

sketchybar --set "$NAME" label="${FREE:-?}% free" icon.color="$COLOR" label.color="$COLOR"
