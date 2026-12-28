#!/bin/bash

# Function to get color based on signal strength
get_signal_color() {
    local quality=$1
    if [ $quality -ge 80 ]; then
        echo "#00FF00"  # Strong signal (Green)
    elif [ $quality -ge 60 ]; then
        echo "#FFFF00"  # Good signal (Yellow)
    elif [ $quality -ge 40 ]; then
        echo "#FFA500"  # Fair signal (Orange)
    else
        echo "#FF0000"  # Weak signal (Red)
    fi
}

# Function to get WiFi info
get_wifi_info() {
    local interface="$1"
    local quality=$(grep "$interface" /proc/net/wireless | awk '{print int($3 * 100 / 70)}')
    local essid=$(iwgetid -r)
    if [ -n "$essid" ]; then
        local color=$(get_signal_color $quality)
        echo "📡 ${quality}% @ ${essid}"
        echo "📡 ${quality}% @ ${essid}"
        echo "$color"
    else
        echo "📡 down"
        echo "📡 down"
        echo "#FF0000"
    fi
}

# Function to get Ethernet info
get_ethernet_info() {
    local interface="$1"
    local ip=$(ip addr show dev "$interface" | awk '/inet / || /inet6 .* scope global/ {print $2; exit}' | cut -d/ -f1)
    echo "🌐 ${ip}"
    echo "🌐 ${ip}"
    echo "#FFFFFF"
}

# The connection in use: the interface of the default route with the lowest
# metric. Wi-Fi can be up beside a cable (or a bridge on it) that carries the traffic.
# A route stays listed when its cable is unplugged, marked linkdown: skip it.
# IPv4 first; on a network with IPv6 only, its default route.
default_interface() {
    ip "$1" route show default | awk '!/ linkdown/ && !/ dead/ {
    metric = 0; dev = ""
    for (i = 1; i < NF; i++) { if ($i == "metric") metric = $(i + 1); if ($i == "dev") dev = $(i + 1) }
    if (best == "" || metric < lowest) { best = dev; lowest = metric }
} END { print best }'
}
interface=$(default_interface -4)
[ -n "$interface" ] || interface=$(default_interface -6)

case "$interface" in
    "")
        echo "🌐 down"
        echo "🌐 down"
        echo "#FF0000" ;;
    wl*) get_wifi_info "$interface" ;;
    *) get_ethernet_info "$interface" ;;
esac
