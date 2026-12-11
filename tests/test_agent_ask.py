"""agent_ask.py: does a finished agent turn ask the user something?

Run with python3 -m unittest discover -s tests. The hook test starts its own
tmux server on a private socket; no live tmux is touched.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "home/.claude/scripts/agent_ask.py"
HOOK = ROOT / "home/.claude/scripts/tmux-agent-status.sh"
spec = importlib.util.spec_from_file_location("agent_ask", PATH)
agent_ask = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent_ask)


class ClassifyTests(unittest.TestCase):
    # Closing lines of real replies, from sessions on 2026-12-10/11.
    ASKS = [
        "Shall I merge #1002? It's behind a flag that's off.",
        "This flaky test now fails on most PRs. Can I fix it? My guess is shared keystore files.",
        "**Merge order:** I'd merge #1012 first, then update #1013. Both need your yes.",
        "Three open questions for you:\n- the trickle allowance (I recommend no);\n- the late-week sweep beyond 50%;",
        "What's left is yours: merge it, then run `git push aur` with your AUR key.",
        "Still waiting on you: the one-time cleanup of old inbox mail.",
        "Merge #2027 once CI is green. I can merge it for you when that happens if you'd like.",
        "Before you send, one judgment call: cut that sentence?\n\nThe text is also in drafts/x.md.",
        "The Bokio contract is still unsaved while I wait for your tax table and job title.",
        "**Need your yes or no:**\n- aw-webui#1331: the P1 above.\n\nThe journal entry is committed and pushed.",
        "Want me to stack it on #986?",
        "Should I push it?\n\nI wrote the session journal in erbot, committed and pushed.",
    ]
    DONE = [
        "I merged PR #995 into `main` as a single squashed commit.",
        "Journal entry: `journal/2026-12-08/x.md`, committed and pushed in erbot.",
        "I'll check the full-day numbers tomorrow and post them on #1971.",
        "Phone sync is working again. Nothing is left open from this session.",
        # "can i"/"should i"/"may i" only as whole words.
        "We can implement it later.",
        "This should improve load time.",
        "The change may impact X.",
        "Should it fail, re-run the job.",
        # Reassurances, not handoffs.
        "All merged; nothing is waiting on you.",
        "No open questions for you.",
        "Nothing here is waiting for your input.",
        "There isn't anything that needs your yes.",
        # A question earlier in the reply, answered by the reply itself.
        "Why did CI fail? A runner died.\n\nI re-ran it and it passed.\nMerged.\nBranch deleted.\nJournal pushed.",
        # A "?" inside code or a URL is not a question.
        "Fixed the glob in `ls *.py?`.",
        "Docs: https://example.com/search?q=x",
        "",
    ]

    def test_asks(self):
        for text in self.ASKS:
            with self.subTest(text=text):
                self.assertTrue(agent_ask.asks(text))

    def test_done(self):
        for text in self.DONE:
            with self.subTest(text=text):
                self.assertFalse(agent_ask.asks(text))


class TranscriptTests(unittest.TestCase):
    def write(self, entries, junk=b""):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        self.addCleanup(os.unlink, path)
        with os.fdopen(fd, "wb") as f:
            f.write(junk)
            for e in entries:
                f.write(json.dumps(e).encode() + b"\n")
        return path

    def test_last_assistant_text_skips_tool_calls_and_user_turns(self):
        path = self.write([
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "old"}]}},
            {"type": "user", "message": {"content": "assistant said?"}},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": "Merge it?"}, {"type": "text", "text": "Say go."}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
            {"type": "system", "subtype": "stop_hook_summary"},
        ], junk=b'{"type": "assistant", cut mid-line\n')
        self.assertEqual(agent_ask.last_assistant_text(path), "Merge it?\nSay go.")

    def test_missing_transcript(self):
        self.assertIsNone(agent_ask.last_assistant_text("/nonexistent.jsonl"))

    def test_hook_message_beats_transcript(self):
        path = self.write([{"type": "assistant", "message": {"content": "from transcript"}}])
        hook = {"last_assistant_message": "from hook", "transcript_path": path}
        self.assertEqual(agent_ask.hook_text(hook), "from hook")
        self.assertEqual(agent_ask.hook_text({"transcript_path": path}), "from transcript")
        self.assertIsNone(agent_ask.hook_text({}))


@unittest.skipUnless(shutil.which("tmux"), "tmux not installed")
class HookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sock = os.path.join(self.tmp, "s")
        self.tmux("-f", "/dev/null", "new-session", "-d", "-s", "t", "sh")
        self.addCleanup(self.tmux, "kill-server")
        self.pane = self.tmux("display", "-p", "#{pane_id}").strip()

    def tmux(self, *args):
        return subprocess.run(["tmux", "-S", self.sock, *args], capture_output=True, text=True).stdout

    def opt(self, name):
        return self.tmux("display", "-p", "-t", self.pane, "#{%s}" % name).strip()

    def hook(self, state, message=None):
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        env.update(TMUX=f"{self.sock},0,0", TMUX_PANE=self.pane, AGY_TITLE="/nonexistent",
                   VTABS="/nonexistent", AGENT_ASK=str(PATH))
        payload = json.dumps({"last_assistant_message": message} if message else {})
        subprocess.run([str(HOOK), state], input=payload, capture_output=True, text=True, env=env, check=True)

    def wait_ask(self, want):
        end = time.time() + 5
        while time.time() < end and self.opt("@agent-ask") != want:
            time.sleep(0.05)
        self.assertEqual(self.opt("@agent-ask"), want)

    def test_a_turn_that_asks_is_stamped_with_its_own_start(self):
        self.hook("working")
        self.hook("done", "Merged. Want me to delete the branch?")
        since = self.opt("@agent-state-since")
        self.wait_ask(since)
        # A turn that just finishes drops the mark.
        self.hook("working")
        self.hook("done", "Branch deleted.")
        self.wait_ask("")
        # A new session in the pane, or its end, drops it too.
        self.hook("done", "Ok to push?")
        self.wait_ask(self.opt("@agent-state-since"))
        self.hook("idle")
        self.assertEqual(self.opt("@agent-ask"), "")
        self.hook("done", "Ok to push?")
        self.wait_ask(self.opt("@agent-state-since"))
        self.hook("clear")
        self.assertEqual(self.opt("@agent-ask"), "")

    def run_ask(self, turn, message):
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        env.update(TMUX=f"{self.sock},0,0", VTABS="/nonexistent")
        payload = json.dumps({"last_assistant_message": message})
        subprocess.run([sys.executable, str(PATH), self.pane, turn], input=payload,
                       capture_output=True, text=True, env=env, check=True)

    def test_a_late_classification_never_touches_a_newer_turn(self):
        self.tmux("set-option", "-p", "-t", self.pane, "@agent-state-since", "200")
        # The hook for turn 100 finishes after turn 200 has begun: no stamp.
        self.run_ask("100", "Merge it?")
        self.assertEqual(self.opt("@agent-ask"), "")
        # ...and an old non-question can't clear turn 200's mark.
        self.run_ask("200", "Ok to push?")
        self.assertEqual(self.opt("@agent-ask"), "200")
        self.run_ask("100", "Done.")
        self.assertEqual(self.opt("@agent-ask"), "200")
        # Not a pane id or turn: ignored.
        self.run_ask("200; kill-server", "Done.")
        self.assertEqual(self.opt("@agent-ask"), "200")


if __name__ == "__main__":
    unittest.main()
