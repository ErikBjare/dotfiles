#!/usr/bin/env python3
"""Title an Antigravity (agy) pane with its conversation's title.

Claude Code names its terminal ("✳ Fix the flaky test"), so tmux, vtabs and
ActivityWatch see what each session is about. agy sets no title: its pane
showed the command line ("agy -c"). agy keeps a generated title per
conversation in its summaries database; tmux-agent-status.sh runs this from
agy's hooks with the root conversation id, and it sets the pane title from it
(select-pane -T, as an OSC title would). The title appears some turns in and
can change, so this runs again until one is set and at every turn's end.

    agy-title.py PANE CONVERSATION_ID

$AGY_SUMMARIES_DB overrides the database path (tests). Read-only; any
failure (no database, locked, schema change) leaves the title alone.
"""

import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

DB = "~/.gemini/antigravity-cli/conversation_summaries.db"
# Like Claude Code's "✳ ": marks the title as an agent's, for ActivityWatch
# rules and the like (vtabs strips leading glyphs from labels).
PREFIX = "✦ "


def lookup(conversation: str) -> str:
    path = Path(os.path.expanduser(os.environ.get("AGY_SUMMARIES_DB") or DB))
    if not path.exists():
        return ""
    try:
        con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)
        try:
            row = con.execute(
                "SELECT title FROM conversation_summaries WHERE conversation_id = ?",
                (conversation,),
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return ""
    # One line, no control characters: it becomes a terminal title.
    return re.sub(r"[\x00-\x1f\x7f]+", " ", row[0]).strip() if row and row[0] else ""


def main(argv: list[str]) -> None:
    if len(argv) != 3 or not re.fullmatch(r"%\d+", argv[1]):
        raise SystemExit(__doc__)
    pane, conversation = argv[1], argv[2]
    title = lookup(conversation)
    if not title:
        return
    title = PREFIX + title
    current = subprocess.run(
        ["tmux", "display", "-p", "-t", pane, "#{pane_title}"],
        capture_output=True, text=True, timeout=5,
    ).stdout.rstrip("\n")
    # @agent-title-conv: which conversation the title is for, so the hook
    # stops looking it up on every tool call once it is known.
    args = ["set-option", "-p", "-t", pane, "@agent-title-conv", conversation]
    if current != title:
        # select-pane -T expands formats: the title is model-written text
        # (possibly from fetched content), so "#(cmd)" must not run cmd.
        args = ["select-pane", "-t", pane, "-T", title.replace("#", "##"), ";", *args]
    subprocess.run(["tmux", *args], capture_output=True, timeout=5)


if __name__ == "__main__":
    main(sys.argv)
