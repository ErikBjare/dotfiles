# Agent Sessions (Raycast)

Search the agent sessions running in tmux (Claude Code, agy, Codex, gptme;
local and on hosts reached by ssh/mosh windows), plus every other tmux window,
and jump to one. Raycast filters the list as you type, over titles, repos,
directories, PRs/issues the session touched, tmux locations and hosts.

- Enter: switch tmux to the session's pane and bring the terminal forward
- Other actions: open a PR/issue the session acted on, copy the session id,
  location or directory

The data comes from `~/.tmux/vtabs-sessions.sh sessions --json --all`
(`vtabs.py sessions`), the same lookup as the tmux picker (prefix + j) and
`vtabs-find.sh`. Set `VTABS_TERMINAL_APP` if the terminal is not Ghostty.

Install (a local development extension; nothing is published):

    cd macos/raycast/agent-sessions
    npm install
    npm run dev     # imports it into Raycast; stop with Ctrl-C, it stays
