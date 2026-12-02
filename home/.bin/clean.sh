#!/bin/bash
# clean.sh — free disk space by clearing package-manager and tool caches.
# Usage: clean.sh [-y] [-n]
#   -y  non-interactive: answer yes to all prompts
#   -n  dry-run: show what would be removed, delete nothing

set -e  # exit on error

YES=false
DRY=false
while getopts "yn" opt; do
  case $opt in
    y) YES=true ;;
    n) DRY=true ;;
    *) echo "Usage: $(basename "$0") [-y] [-n]"; exit 1 ;;
  esac
done

# bytes -> human readable
human_readable() {
    echo "$1" | awk '{ split("B KB MB GB TB PB", v); s=1; while ($1 > 1024) { $1 /= 1024; s++ } printf "%.1f %s", $1, v[s] }'
}

# free space on / in bytes (df -k for consistent units across macOS/Linux)
free_bytes() {
    echo $(( $(df -k / | tail -1 | awk '{print $4}') * 1024 ))
}

FREE_BEFORE=$(free_bytes)
echo "Free space before clean: $(human_readable "$FREE_BEFORE")"

# measure, remove, and report each path; silently skips paths that don't exist
# (unmatched globs pass through literally and fail the -e test)
clean_path() {
    local path size_kb
    for path in "$@"; do
        [ -e "$path" ] || continue
        size_kb=$(du -sk "$path" 2>/dev/null | cut -f1)
        if $DRY; then
            echo "  would remove $path ($(human_readable $((size_kb * 1024))))"
        else
            # a busy cache (e.g. uv while a uv tool runs) can leave non-empty dirs;
            # report it and carry on instead of letting set -e abort the whole run
            if rm -rf "$path" 2>/dev/null; then
                echo "  removed $path ($(human_readable $((size_kb * 1024))))"
            else
                echo "  partly removed $path (some files in use) — was $(human_readable $((size_kb * 1024)))"
            fi
        fi
    done
}

echo
echo "# Package-manager and tool caches"
clean_path ~/.cache/uv ~/Library/Caches/uv
clean_path ~/.cache/pip/http* ~/.cache/pip/wheels ~/.cache/pipenv/http
clean_path ~/.cache/pypoetry/artifacts ~/.cache/pypoetry/*cache
clean_path ~/.cache/yarn
clean_path ~/.npm/_cacache
clean_path ~/.cargo/registry
# NOTE: ~/.cache/huggingface holds downloaded models — clean manually if unwanted

if command -v pnpm > /dev/null; then
    echo "  pruning pnpm store ($(du -sk ~/Library/pnpm/store ~/.local/share/pnpm/store 2>/dev/null | awk '{s+=$1} END {printf "%.1f GB", s/1024/1024}'))"
    $DRY || pnpm store prune > /dev/null 2>&1 || true
fi

if [[ "$(uname)" == "Darwin" ]]; then
    echo
    echo "# macOS caches (~/Library/Caches)"
    clean_path ~/Library/Caches/pip
    clean_path ~/Library/Caches/pypoetry/virtualenvs ~/Library/Caches/pypoetry/artifacts ~/Library/Caches/pypoetry/cache
    clean_path ~/Library/Caches/ms-playwright  # TODO: only clean old versions?
    clean_path ~/Library/Caches/go-build
    clean_path ~/Library/Developer/Xcode/DerivedData
    if command -v brew > /dev/null; then
        echo "  brew cleanup (downloads + old versions)"
        $DRY || brew cleanup --prune=all -s > /dev/null 2>&1 || true
        clean_path ~/Library/Caches/Homebrew
    fi
fi

# truncate runaway service logs (>500MB), keeping the last 10MB
# (truncate in place — the services keep their file handles open)
for logfile in /opt/homebrew/var/log/*.log; do
    [ -f "$logfile" ] || continue
    size_kb=$(du -sk "$logfile" | cut -f1)
    if [ "$size_kb" -gt 512000 ]; then
        echo
        echo "# Truncating oversized log: $logfile ($(human_readable $((size_kb * 1024))))"
        if ! $DRY; then
            tail -c 10m "$logfile" > "$logfile.tail.tmp"
            : > "$logfile"
            cat "$logfile.tail.tmp" > "$logfile"
            rm -f "$logfile.tail.tmp"
        fi
    fi
done

if command -v yay > /dev/null; then
    echo
    echo "# pacman cache (yay)"
    $DRY || yay -Scc --noconfirm
fi

if command -v docker > /dev/null && docker info > /dev/null 2>&1; then
    echo
    echo "# Docker"
    docker system df
    if $DRY || $YES || { read -p "Prune dangling images + build cache? (y/N): " -n 1 -r; echo; [[ $REPLY =~ ^[Yy]$ ]]; }; then
        $DRY || docker image prune -f
        $DRY || docker builder prune -f
    fi
    # volumes are never pruned automatically — check `docker volume ls` yourself
fi

# Stale build output: Cargo target/ dirs (identified by Cargo's CACHEDIR.TAG) of at
# least CLEAN_BUILD_MIN_GB that nothing has written to in CLEAN_STALE_DAYS days.
# They regenerate on the next build. Roots: CLEAN_BUILD_ROOTS (colon-separated).
# (bash 3.2-safe: macOS /bin/bash has no mapfile)
STALE_DAYS=${CLEAN_STALE_DAYS:-30}
BUILD_MIN_KB=$(( ${CLEAN_BUILD_MIN_GB:-1} * 1024 * 1024 ))
IFS=: read -r -a BUILD_ROOTS <<< "${CLEAN_BUILD_ROOTS:-$HOME/Programming:$HOME/work:$HOME/src}"
stale_targets=()
stale_sizes=()
stale_kb=0
for root in "${BUILD_ROOTS[@]}"; do
    [ -d "$root" ] || continue
    while IFS= read -r -d '' tag; do
        t=$(dirname "$tag")
        # only real Cargo output: a dir named target, tagged, next to a Cargo.toml
        [ "$(basename "$t")" = target ] && [ -f "$(dirname "$t")/Cargo.toml" ] || continue
        # anything written at the top two levels recently => in use, keep it
        [ -n "$(find "$t" -maxdepth 2 -mtime -"$STALE_DAYS" -print -quit 2>/dev/null)" ] && continue
        size_kb=$(du -sk "$t" 2>/dev/null | cut -f1)
        [ "${size_kb:-0}" -ge "$BUILD_MIN_KB" ] || continue
        stale_targets+=("$t")
        stale_sizes+=("$size_kb")
        stale_kb=$((stale_kb + size_kb))
    done < <(find "$root" -maxdepth 6 \( -name .git -o -name node_modules \) -prune -o \
                  -type f -path '*/target/CACHEDIR.TAG' -print0 2>/dev/null)
done
if [ "${#stale_targets[@]}" -gt 0 ]; then
    echo
    echo "# Stale Cargo target/ dirs (nothing written for ${STALE_DAYS}+ days): $(human_readable $((stale_kb * 1024)))"
    for i in "${!stale_targets[@]}"; do
        echo "  $(human_readable $((stale_sizes[i] * 1024)))  ${stale_targets[i]}"
    done
    if ! $DRY && { $YES || { read -p "Remove these target/ dirs? (y/N): " -n 1 -r; echo; [[ $REPLY =~ ^[Yy]$ ]]; }; }; then
        for t in "${stale_targets[@]}"; do
            # re-check right before deleting: still a tagged Cargo target dir
            [ "$(basename "${t:?}")" = target ] && [ -f "$t/CACHEDIR.TAG" ] && rm -rf "$t" \
                || echo "  skipped $t"
        done
        echo "  removed ${#stale_targets[@]} target/ dir(s)"
    fi
fi

# TM exclusions do NOT apply to local snapshots (they're whole-volume), so
# deletions stay pinned for up to 24h unless we thin the snapshots ourselves
if [[ "$(uname)" == "Darwin" ]]; then
    SNAP_COUNT=$(tmutil listlocalsnapshots / 2>/dev/null | { grep -c com.apple.TimeMachine || true; })
    if [ "$SNAP_COUNT" -gt 0 ]; then
        echo
        echo "# $SNAP_COUNT local Time Machine snapshot(s) may pin the deleted data"
        if $DRY || $YES || { read -p "Thin local snapshots to release the space? (y/N): " -n 1 -r; echo; [[ $REPLY =~ ^[Yy]$ ]]; }; then
            $DRY || tmutil thinlocalsnapshots / 999999999999 4 > /dev/null || true
        fi
    fi
fi

echo
# Report only: things that are your call (data, games, apps), never deleted here.
echo "Not cleaned automatically, check manually if large:"
du -sk ~/Downloads ~/.cache/huggingface ~/.Trash ~/.local/share/Trash 2>/dev/null \
    | awk '$1 > 102400 {printf "  %.1f GB  %s\n", $1/1024/1024, $2}'

# installed Steam games, largest first, with last-played date
for lib in "$HOME/Library/Application Support/Steam/steamapps" "$HOME/.local/share/Steam/steamapps"; do
    [ -d "$lib" ] || continue
    for acf in "$lib"/appmanifest_*.acf; do
        [ -f "$acf" ] || continue
        awk -F'"' '$2=="name"{n=$4} $2=="SizeOnDisk"{s=$4} $2=="LastPlayed"{p=$4}
                   END{if (s > 1073741824) print s "\t" p "\t" n}' "$acf"
    done | sort -rn | head -5 | while IFS=$'\t' read -r bytes played name; do
        last=$(perl -MPOSIX -e 'print $ARGV[0] ? strftime("%Y-%m-%d", localtime($ARGV[0])) : "never"' "$played")
        printf "  %.1f GB  Steam: %s (last played %s)\n" "$(echo "$bytes" | awk '{print $1/1073741824}')" "$name" "$last"
    done
done

# large apps (macOS) and Android emulator images
if [[ "$(uname)" == "Darwin" ]]; then
    du -sk /Applications/* 2>/dev/null | awk '$1 > 5*1024*1024 {printf "  %.1f GB  %s\n", $1/1024/1024, $2}'
fi
for avd in "$HOME"/.android/avd/*.avd; do
    [ -d "$avd" ] && du -sk "$avd" | awk '$1 > 1024*1024 {printf "  %.1f GB  Android emulator image %s\n", $1/1024/1024, $2}'
done

# leftovers from moves/migrations kept "until verified"
for root in "${BUILD_ROOTS[@]}"; do
    [ -d "$root" ] || continue
    find "$root" -maxdepth 3 -type d \( -name '*.moved-*' -o -name '*.old' -o -name '*.bak' \) -prune -print0 2>/dev/null \
        | while IFS= read -r -d '' d; do
            du -sk "$d" | awk '$1 > 1024*1024 {printf "  %.1f GB  leftover %s\n", $1/1024/1024, $2}'
        done
done

FREE_AFTER=$(free_bytes)
echo
echo "Free space after clean: $(human_readable "$FREE_AFTER")"
FREED=$((FREE_AFTER - FREE_BEFORE))
if $DRY; then
    :
elif [ "$FREED" -le 0 ]; then
    echo "No space was freed"
else
    echo "Freed: $(human_readable "$FREED")"
fi
