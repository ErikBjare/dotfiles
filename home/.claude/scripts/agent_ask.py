#!/usr/bin/env python3
"""Does an agent's finished turn end by asking the user something?

vtabs marks a window whose last turn asked for an answer ("Merge #12?", "Want me
to...", "Both need your yes") with an amber "?" instead of the plain "+" of a
finished turn, so the windows waiting on you stand out from the ones that are
just done. Claude Code reports only "done" at the end of a turn (its "waiting
for input" is a permission prompt), so the question has to be read from the
reply itself.

Called from tmux-agent-status.sh on the Stop hook with the hook's JSON on stdin:

    agent_ask.py PANE TURN

reads the last assistant message (the hook's "last_assistant_message" when the
harness sends it, else the tail of "transcript_path") and sets the pane option
@agent-ask to TURN, the pane's @agent-state-since when the hook ran, if it
asks, so the mark belongs to this turn only: the next turn changes
@agent-state-since and the mark lapses without anyone clearing it. A turn that
doesn't ask unsets it. Either write happens only while the pane is still on
TURN: the hook runs this in the background, and a newer turn may have begun
(and been classified) by the time the transcript is read.

    agent_ask.py --classify [FILE]

prints "ask" or "done" for a message (stdin when FILE is omitted), for tuning.
"""

import json
import os
import re
import shlex
import subprocess
import sys

TAIL_BYTES = 512 * 1024  # a turn's closing message is near the end of the transcript

# Phrases that hand the next move to the user, in the closing lines of a reply.
HANDOFF = re.compile(
    r"(?ix)"
    r"\b(?:(?:want\ me\ to|shall\ i|should\ i|can\ i|may\ i|do\ you\ want|would\ you\ like)\b"
    r"|needs?\ your\ (?:yes|go|ok|okay|go-ahead|approval|call|decision|answer|input)"
    r"|wait(?:ing)?\ (?:on|for)\ (?:you\b|your\ )"
    r"|(?:questions?|decisions?)\ for\ you"
    r"|(?:is|are)\ (?:yours|your\ call|up\ to\ you)|yours\ to\ decide|for\ you\ to\ decide"
    r"|your\ (?:call|decision)\s*:|judge?ment\ call"
    r"|if\ you'?d\ like|if\ you\ want\ me\ to"
    r"|let\ me\ know\ (?:if|whether|which|when)"
    r"|say\ (?:go|yes|the\ word)\b)"
)
# A handoff phrase after one of these in the same sentence says the opposite:
# "nothing is waiting on you", "no open questions for you".
NEGATION = re.compile(r"(?i)\b(?:no|not|nothing|none|never|without)\b|n't\b")
# Text that can't end a question: inline code, URLs, link targets.
NOISE = re.compile(r"`[^`]*`|https?://\S+|\]\([^)]*\)")
CLOSING_LINES = 6  # closing lines that may carry a handoff phrase
QUESTION_LINES = 3  # closing lines that may end in "?"


def closing_lines(text, n):
    lines = [line.strip() for line in text.strip().splitlines()]
    return [line for line in lines if line][-n:]


def asks(text):
    """True if the closing lines of a reply ask the user for something."""
    if not text or not text.strip():
        return False
    tail = [NOISE.sub("", line) for line in closing_lines(text, CLOSING_LINES)]
    for line in tail[-QUESTION_LINES:]:
        if line.rstrip(" *_\"'”’)]").endswith("?"):
            return True
    return any(handoff(line) for line in tail)


def handoff(line):
    """A handoff phrase in LINE whose sentence doesn't negate it first."""
    for match in HANDOFF.finditer(line):
        sentence = re.split(r"[.;!?:]\s", line[: match.start()])[-1]
        if not NEGATION.search(sentence):
            return True
    return False


def message_text(entry):
    """The text blocks of a transcript entry that is an assistant message."""
    if entry.get("type") != "assistant":
        return None
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(t for t in texts if t) or None


def last_assistant_text(path):
    """The last assistant text in a Claude Code transcript (JSONL)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(size - TAIL_BYTES, 0))
            data = f.read()
    except OSError:
        return None
    for raw in reversed(data.splitlines()):
        if b'"assistant"' not in raw:
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue  # the first line of the tail may be cut
        text = message_text(entry)
        if text:
            return text
    return None


def hook_text(hook):
    text = hook.get("last_assistant_message")
    if isinstance(text, str) and text.strip():
        return text
    path = hook.get("transcript_path")
    return last_assistant_text(path) if isinstance(path, str) and path else None


def tmux(*args):
    return subprocess.run(["tmux", *args], capture_output=True, text=True, check=False)


def mark(pane, turn, hook):
    if not re.fullmatch(r"%\d+", pane) or not turn.isdigit():
        return
    write = f"set-option -p -t {pane} @agent-ask {turn}" if asks(hook_text(hook) or "") else (
        f"set-option -pu -t {pane} @agent-ask")
    still = f"#{{==:#{{@agent-state-since}},{turn}}}"
    tmux("if-shell", "-F", "-t", pane, still, write)
    # A question asked while you watch counts as seen at once, as the hook
    # does for a finish; also for a turn still waiting on background work,
    # which the hook doesn't mark, so prefix+g doesn't keep coming back to it.
    vtabs = os.environ.get("VTABS") or os.path.expanduser("~/.tmux/vtabs.py")
    if write.startswith("set-option -p ") and os.path.isfile(vtabs):
        tmux("run-shell", "-b", f"python3 {shlex.quote(vtabs)} #{{q:socket_path}} seen")
    # The hook's own refresh ran before this finished: wake the vtabs hub.
    tmux("wait-for", "-S", "vtabs-wake")


def main(argv):
    if argv[:1] == ["--classify"]:
        text = open(argv[1]).read() if len(argv) > 1 else sys.stdin.read()
        print("ask" if asks(text) else "done")
        return 0
    if len(argv) != 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        hook = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        hook = {}
    if not isinstance(hook, dict):
        hook = {}
    mark(argv[0], argv[1], hook)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
