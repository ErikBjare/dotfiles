#!/bin/sh
# Agent hook -> tmux agent badge (see ~/.tmux/agent-status.conf), for Claude
# Code (~/.claude/settings.json), Codex (~/.codex/hooks.json) and Antigravity's
# agy (~/.gemini/config/hooks.json -> ~/.tmux/agy-hooks.json).
#
# gptme reports state as OSC 7501 on its terminal, which agent-status.py reads
# through pipe-pane. These agents run hooks without a controlling terminal
# (/dev/tty is unavailable), so an OSC write can't reach the pane. Instead set
# the same @agent-state pane option the bridge sets. No-op outside tmux.
#
# usage (from the agent's hooks): tmux-agent-status.sh STATE
#   STATE: idle | working | done | blocked | error | clear
#
# "done" (the Stop hook) becomes "waiting" while the session still has
# background work running: a run_in_background shell or a Monitor keeps its
# task output file open, and Claude resumes on its own when it finishes. Only
# background work can hold one at Stop, since no foreground command is running.
# Work that never ends (a dev server) would hide the finish, so vtabs counts
# a waiting older than 10 minutes as done (WAITING_MAX in vtabs.py).

input=$(cat 2>/dev/null)   # the hook's JSON input
[ -n "$TMUX" ] && [ -n "$TMUX_PANE" ] || exit 0

background_running() {
    command -v lsof >/dev/null 2>&1 || return 1
    sid=$(printf '%s' "$input" |
        sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([A-Za-z0-9-]*\)".*/\1/p' | head -n 1)
    [ -n "$sid" ] || return 1
    for dir in "${CLAUDE_CODE_TMPDIR:-/tmp}/claude-$(id -u)"/*/"$sid"/tasks; do
        set -- "$dir"/*.output
        # lsof exits 1 if any listed file is not open: test its output.
        [ -e "$1" ] && [ -n "$(lsof -t -- "$@" 2>/dev/null)" ] && return 0
    done
    return 1
}

# agy runs hooks for subagents too ("conversationId" differs from its
# "rootConversationId"): only the root conversation's events set the state,
# or a background subagent's tool call would turn a waiting turn into working.
json_field() {
    printf '%s' "$input" | sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" | head -n 1
}

state=$1
conv=$(json_field conversationId)
root=$(json_field rootConversationId)
[ -n "$root" ] && [ -n "$conv" ] && [ "$conv" != "$root" ] && exit 0
if [ "$state" = "done" ]; then
    if background_running; then
        state=waiting
    elif printf '%s' "$input" | grep -q '"fullyIdle"[[:space:]]*:[[:space:]]*false'; then
        state=waiting # agy: the turn ended with its own background work still running
    fi
fi
set -- "$state"

# @agent-session: which session runs here, for the pane -> session map that
# ~/.tmux/agent-sessions.py saves with each tmux-resurrect save (resurrect
# restores agent panes as shells; tmux-resume-agents resumes them). Claude
# Code and Codex send session_id, agy its root conversationId. Set at session
# start and each turn's end, not on every tool call; a /clear or resume
# brings a new id with its SessionStart. Not in a pane where gptme runs
# (@agent-harness, unset when it exits): an agent it started isn't the pane's.
case "$1" in
idle | done | waiting | blocked)
    sid=$(json_field session_id)
    [ -n "$sid" ] || sid=${root:-$conv}
    [ -n "$sid" ] && [ "$(tmux display-message -p -t "$TMUX_PANE" '#{@agent-harness}' 2>/dev/null)" != gptme ] &&
        tmux set-option -p -t "$TMUX_PANE" @agent-session "$sid" 2>/dev/null ;;
esac

# @agent-state-since: epoch of the last state *change*, kept across repeats
# ("working" fires after every tool call); vtabs shows it as an age ("2m").
# Same command as set_state() in ~/.tmux/agent-status.py.
case "$1" in
    clear) # SessionEnd: also the statusline's @cc-* (vtabs widget) numbers and @agent-refs
        tmux set-option -pu -t "$TMUX_PANE" @agent-state \; \
            set-option -pu -t "$TMUX_PANE" @agent-state-since \; \
            set-option -pu -t "$TMUX_PANE" @agent-harness \; \
            set-option -pu -t "$TMUX_PANE" @cc-model \; \
            set-option -pu -t "$TMUX_PANE" @cc-ctx \; \
            set-option -pu -t "$TMUX_PANE" @cc-cost \; \
            set-option -pu -t "$TMUX_PANE" @cc-cache-exp \; \
            set-option -pu -t "$TMUX_PANE" @agent-refs \; \
            set-option -pu -t "$TMUX_PANE" @agent-ask \; \
            set-option -pu -t "$TMUX_PANE" @agent-topic \; \
            set-option -pu -t "$TMUX_PANE" @agent-session
        # ...and statusline.py's "already exported" cache for this pane, so
        # the next session in it exports even if its values are the same.
        rm -f "${TMPDIR:-/tmp}"/claude-statusline/tmux-*-"${TMUX_PANE#%}".json ;;
    idle) # SessionStart (all three agents): a new session owns this pane, so
        # refs a previous session left (killed before SessionEnd) are dropped,
        # and statusline.py's export cache with them: a statusline that runs
        # here re-exports this session's own refs on its next render.
        tmux set-option -pF -t "$TMUX_PANE" @agent-state-since \
            "#{?#{&&:#{==:#{@agent-state},$1},#{@agent-state-since}},#{@agent-state-since},$(date +%s)}" \; \
            set-option -p -t "$TMUX_PANE" @agent-state "$1" \; \
            set-option -pu -t "$TMUX_PANE" @agent-refs \; \
            set-option -pu -t "$TMUX_PANE" @agent-ask
        rm -f "${TMPDIR:-/tmp}"/claude-statusline/tmux-*-"${TMUX_PANE#%}".json ;;
    working | waiting | done | blocked | error)
        tmux set-option -pF -t "$TMUX_PANE" @agent-state-since \
            "#{?#{&&:#{==:#{@agent-state},$1},#{@agent-state-since}},#{@agent-state-since},$(date +%s)}" \; \
            set-option -p -t "$TMUX_PANE" @agent-state "$1" ;;
    *) exit 0 ;;
esac 2>/dev/null
# A turn that ends by asking you something gets vtabs' amber "?": agent_ask.py
# reads the reply (the hook's last_assistant_message, else its transcript_path)
# and stamps @agent-ask with this turn's @agent-state-since, so the mark lapses
# by itself when the next turn starts. In the background: it reads a file, so
# it gets this turn's stamp now and writes only if the pane is still on it.
ask=${AGENT_ASK:-$HOME/.claude/scripts/agent_ask.py}
case "$1" in
done | waiting)
    turn=$(tmux display -p -t "$TMUX_PANE" '#{@agent-state-since}' 2>/dev/null)
    [ -f "$ask" ] && [ -n "$turn" ] &&
        printf '%s' "$input" | python3 "$ask" "$TMUX_PANE" "$turn" >/dev/null 2>&1 & ;;
esac
# Finished or blocked while you watch: vtabs marks it seen at once (dim +).
# A waiting turn whose background work never ends (a dev server) must still
# surface: vtabs.py expire turns it into done after @vtabs-waiting-max seconds
# (default 600) if it is still the same turn, then marks it seen like a direct
# finish. The sleep runs under tmux (run-shell -b), not this hook.
vtabs=${VTABS:-$HOME/.tmux/vtabs.py}
if [ -f "$vtabs" ]; then
    case "$1" in
    done | blocked | error)
        tmux run-shell -b "python3 '$vtabs' #{q:socket_path} seen" 2>/dev/null ;;
    waiting)
        since=$(tmux display -p -t "$TMUX_PANE" '#{@agent-state-since}' 2>/dev/null)
        max=$(tmux show-options -gqv @vtabs-waiting-max 2>/dev/null)
        case "$max" in '' | *[!0-9]*) max=600 ;; esac
        case "$since" in '' | *[!0-9]*) ;; *)
            tmux run-shell -b "sleep $max && python3 '$vtabs' #{q:socket_path} expire $TMUX_PANE $since" 2>/dev/null ;;
        esac ;;
    esac
fi
# agy sets no terminal title: name its pane after the conversation (as Claude
# Code does), once known; again at each turn's end, as agy may retitle it.
title=${AGY_TITLE:-$HOME/.tmux/agy-title.py}
if [ -n "$conv" ] && [ -f "$title" ]; then
    known=
    [ "$1" = working ] && known=$(tmux display -p -t "$TMUX_PANE" '#{@agent-title-conv}' 2>/dev/null)
    [ "$known" = "$conv" ] || python3 "$title" "$TMUX_PANE" "$conv" >/dev/null 2>&1 &
fi
tmux refresh-client -S 2>/dev/null
exit 0
