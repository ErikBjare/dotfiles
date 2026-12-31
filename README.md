dotfiles
========

[![Test](https://github.com/ErikBjare/dotfiles/actions/workflows/test.yml/badge.svg)](https://github.com/ErikBjare/dotfiles/actions/workflows/test.yml)
![Works on my machine](https://forthebadge.com/images/badges/works-on-my-machine.svg)

My dotfiles and a nice script for managing them, based on a previously private home repo.

> *Look again at that dot. That's here. That's home. That's us.*
> \- Carl Sagan


## Usage
Just run `setup.sh` and everything will be symlinked to your home dir.
If there are collisions with existing files they will be moved to `./backup/`
*(Always read through random scripts from strangers on the internet before executing)*


## Introduction

We all feel strongly for our dotfiles, so why not share our love by sharing them?

These are my dotfiles that I use on a variety of hosts, from my desktop and laptop, to my servers and Raspberry Pi's.

## Current setup

|               | Now         | Past        |
|---------------|-------------|-------------|
| **DE/WM**       | i3          | xmonad, KDE |
| **Browser**     | firefox     | chromium    |
| **Terminal**    | Alacritty   | terminator  |
| **Shell**       | fish        |
| **Editor**      | Neovim      | Vim, PyCharm (with vim-mode), Eclipse  |
| **Terminal multiplexer** | tmux | screen |
| File synchronization | Syncthing | Dropbox |
| Archival/backup system      | git-annex |         |



## tmux agent status

OSC 7501-speaking programs (including the gptme CLI integration) get event-driven
status badges: `!` blocked, `ERR` error, `~` working, `+` done, `.` idle.
Window badges roll up all splits in that priority order. Split borders show the
exact state; prefix+w includes window badges and pane states. Existing title and
ActivityWatch naming stays unchanged. Python 3 is required.

The bridge reads raw pane output through `pipe-pane`, retaining no logs. It does
not scrape agent text and does not require `allow-passthrough`. Programs that do
not emit OSC 7501 have no status unless their hooks set it (Claude Code, Codex
and agy below); installing this does not add protocol support to anything else.

Reload with `tmux source-file ~/.tmux/master.conf`. Reports begin with the next
state change, not by reconstructing history. Existing logging pipes take
precedence, so panes using another `pipe-pane` consumer are skipped. Normal chat
exit clears status; shell OSC 133 prompt markers also clear it after crashes.
Without those shell markers, a hard-killed agent can leave a stale badge; clear
one with `tmux set-option -pu -t %PANE @agent-state`.

Claude Code runs hooks without a controlling terminal, so it can't emit OSC 7501.
Its hooks (`home/.claude/settings.json`) call
`home/.claude/scripts/tmux-agent-status.sh STATE`, which sets the same pane
option directly: idle on start, working on prompt and after each tool, blocked on
permission prompts and AskUserQuestion, done on Stop, cleared on exit.

Codex and Antigravity's `agy` call the same script from their own hooks:

- **Codex**: `~/.codex/hooks.json` (local, untracked; it also holds machine
  hooks such as moshi-hook). Add `"$HOME/.claude/scripts/tmux-agent-status.sh"
  STATE` command hooks: SessionStart `idle`, UserPromptSubmit/PreToolUse/
  PostToolUse `working`, PermissionRequest `blocked`, Stop `done`, SessionEnd
  `clear`. Hooks run only in the interactive TUI (not `codex exec`), and Codex
  asks you to review and trust new hooks on its next start.
- **agy**: `home/.tmux/agy-hooks.json`, linked as `~/.gemini/config/hooks.json`
  by `setup.sh` (section `agent_hooks`; `~/.gemini` itself holds credentials
  and is not linked). agy's events are SessionStart `idle`, PreInvocation and
  PreToolUse `working`, Stop `done`: a Stop with `fullyIdle: false` (its own
  background work still running) is `waiting`, and subagents' Stops are
  ignored (agy runs every hook for subagents too, so only the root
  conversation's events count). agy has no permission or session-end event, so a pending approval
  shows as `working`, and the state is cleared once the pane is back at its
  shell (below). agy reloads this file in running sessions.

An agent's state is also dropped by the visible vtabs sidebar once its pane's
foreground has been a shell for 15 s and a process scan since shows no stopped
job there (a Ctrl-Z'd agent keeps its state), for agents without a session-end
hook and for crashed ones. An unseen finish or error stays bright until seen. Remote direct SSH output
works if it carries reports; nested remote tmux consumes unknown OSC sequences
and needs a bridge on that server (not enabled automatically).

Test the parser with `python3 -m unittest discover -s tests`.

## tmux vertical tabs

`home/.tmux/vtabs.py` (+ `vtabs.conf`) is a Herdr-inspired sidebar without the
runtime: a narrow pane on the left of every window listing sessions and windows.
Each window is labelled with the full title of its most urgent agent pane (a
Claude Code session name, say) on one line, cut with `…` before a `+N` pane
count, and carries the rolled-up agent state from the badges above (`!` blocked, `x` error,
`~` working, `+` done, `.` idle). Shell panes show their directory, since their
titles are stale.

`prefix+Tab` focuses the sidebar (showing it first if hidden), like `prefix+w`
but persistent: up/down or `j`/`k` switch windows live, `1`-`9` jump, and
Enter/Esc/Right return to the window. `prefix+Tab` again, while the sidebar has
focus, hides the sidebars. Moving left into it with pane navigation works too,
and a click on a window or session switches to it. `prefix+BTab`
(Shift+Tab) hides or shows sidebars everywhere; `set -g @vtabs-enabled on`
before `vtabs.conf` is sourced shows them on start, and `@vtabs-width` sets the
columns (32). Closing a window's last real pane closes the window.

Each sidebar highlights its own window, so it is already drawn when its window
comes into view and switching never waits on a redraw. A sidebar wakes on its
window's `wait-for` channel, polls once a second while visible and repaints
every 30 s while hidden, so the frame tmux shows on a switch is current; keys and clicks go to the running process. The only state is the
`@vtabs-enabled` option, and tmux-resurrect restores sidebars as sidebars. One
sidebar per window keeps pane widths stable when switching windows, at ~15 MB
RSS per window for its Python process. `prefix+w` also shows full agent titles.

A window running `ssh` into a host's tmux is labelled `⇄ host · session` in its
own colour, with the remote session's windows nested under it (polled every 5 s
over the pane's own ssh options and a separate ControlMaster, only while a
sidebar is visible). The host's other sessions, the ones no ssh window here
shows, are listed once at the bottom under `⇄ host`. When ssh exits, the last tree seen stays, dimmed, under
`↳ host: disconnected` until the pane is used again or reconnects. The bottom
rows show `@vtabs-widget` output (default `vtabs-widget.py`: 7-day limit, open
Claude sessions and their spend, ActivityWatch time today).

A window gets one extra row only when one of its panes has something rare and
worth knowing: a listening TCP port below 49152 (`↳ :5173 vite`; OS-assigned
ports, like every Claude Code session's own server, are skipped) or a stopped
job (`stopped: vim`, a forgotten Ctrl-Z). Clicking that row, or `P` in the
focused sidebar, opens the `prefix+P` process tree for the pane. The visible
sidebar scans with one `ps` and one `lsof` every 10 s.

## Links and screenshots across ssh

`home/.tmux/remote.py` (bound in `remote.conf`):

- Double-click a URL in a pane to open it (http/https only): an OSC 8 hyperlink
  (e.g. from Claude Code) or a URL in the text, also when wrapped over lines (any
  row but a short last one). In a pane running `ssh`,
  `localhost`/`127.0.0.1`/`0.0.0.0` URLs mean the remote host: the port is
  forwarded first (`ssh -N -L` with the pane's own ssh options, the same local
  port when free, reused while it lives), then the forwarded URL opens here.
  This works in an ssh pane whose remote tmux takes the mouse too (the URL
  row is handled here; other double-clicks go to the remote). Other
  double-clicks still select and copy a word. `prefix+u` picks any of the
  pane's URLs (newest first, fzf). A client attached over ssh or mosh gets the
  URL on its clipboard instead of a browser on this machine.
- `prefix+C-v` saves the clipboard image as a file where the pane runs (uploaded
  over ssh to `~/.cache/pasted/` for an ssh pane) and types its path, e.g. into
  an agent's prompt on a remote host.
- tmux passes OSC 8 hyperlinks through to Ghostty, so cmd-click works on them.

## tmux session saves

`home/.tmux/autosave.sh` runs tmux-resurrect's save every 15 minutes from a loop
the tmux server starts (`run-shell -b` in `master.conf`, one loop per server via
a pidfile). It replaces continuum's save trigger, a `#()` job in `status-right`
that silently stops when status-right is reset while another tmux server runs,
or while the status bar is hidden. Failed or stale saves show a tmux message.

`home/.tmux/restore-on-start.py` restores the last save when the server starts,
in place of continuum, whose restore is lost if any tmux call hangs in the plugin
loader. It ends stuck clients, compares the windows with the save, tries once
more if some are missing, and logs to `~/.local/state/tmux/restore-on-start.log`.
Agents come back as shells: run `tmux-resume-agents --apply` to resume them.
`~/tmux_no_auto_restore` turns the restore off.

## tmux-run

`home/.bin/tmux-run` is for agents (Claude Code, Codex, gptme) that start a long
command where the human can watch it. `tmux-run -- make test` opens a detached
window in the caller's session (`-t PANE` splits that pane instead, `-t SESSION:`
uses that session, `-d DIR` sets the directory) and prints its pane id, say
`%12`. `tmux-run --wait %12` blocks until the command exits and exits with its
status; `tmux-run --status %12` prints the status or `running`. The pane stays
open with its output and records `@run-status` and `@run-done` (epoch) as pane
options, and signals `tmux wait-for run-12`, so nothing has to scrape the
terminal. One argument runs with `sh -c`; several run as given. The pane gets the
tmux server's environment, not the caller's.

## SSH agent socket

On SSH logins with a forwarded agent, interactive fish links `~/.ssh/agent.sock`
to the newest agent socket and sets `SSH_AUTH_SOCK` to the link
(`home/.config/fish/config.fish`). Shells and tmux panes opened before a
reconnect keep a working agent without reattaching. With concurrent logins the
newest wins; when it disconnects, the next prompt in a shell of a login that is
still connected points the link back at that login's agent. tmux's default
`update-environment` still copies the login's real socket into the session
environment on attach; new panes relink to it, which is the same socket.

## Thanks to...
 - [Johan Bjäreholt](https://github.com/johan-bjareholt/) for his [dotfiles](https://github.com/johan-bjareholt/linux-configs)
 - [brafales](https://github.com/brafales/) for his [XMonad config](https://github.com/brafales/xmonad-config) and [guide](http://thinkingeek.com/2011/11/21/simple-guide-configure-xmonad-dzen2-conky/)
 - Everyone else from whom I stole!
