"""Vertical tabs sidebar (home/.tmux/vtabs.py + vtabs.conf).

Run with python3 -m unittest discover -s tests. Each server test starts its own
tmux server on a private socket with vtabs.conf loaded; mouse tests attach a
client through a pty. No live tmux is touched.
"""

import faulthandler
import fcntl
import importlib.util
import json
import os
import pty
import re
import select
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import types
import unittest
import unittest.mock
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "home/.tmux/vtabs.py"
CONF = ROOT / "home/.tmux/vtabs.conf"

sys.path.insert(0, str(SCRIPT.parent))
import vtabs  # noqa: E402


def pane(**kw):
    base = dict(
        session_id="$0",
        session_name="main",
        session_attached="1",
        window_id="@1",
        window_index="1",
        window_name="w",
        window_active="1",
        window_zoomed_flag="0",
        window_bell_flag="0",
        pane_id="%1",
        pane_active="1",
        pane_width="32",
        pane_height="20",
        pane_current_command="vim",
        pane_current_path="/home/u/proj",
        pane_title="",
        pane_start_command="",
        sidebar=False,
    )
    base["@vtabs"] = ""
    base["@agent-state"] = kw.pop("state", "")
    base["@agent-state-since"] = kw.pop("since", "")
    base["@agent-seen"] = kw.pop("seen", "")
    base.update(kw)
    return base


def text(rows):
    return ["".join(t for t, _ in segs).rstrip() for segs, _, _ in rows]


class TopicTests(unittest.TestCase):
    def apply(self, p, name, title="Cache invalidation"):
        with patch.object(vtabs, "live_panes", return_value=[p]), patch.object(vtabs, "tmux") as run:
            vtabs.topic(name, title, "%1")
            p["@agent-topic"] = run.call_args.args[-1]

    def test_sidebar_search_and_native_rename(self):
        for name in ("claude", "codex", "agy"):
            p = pane(pane_current_command=name, pane_title="✳ Brief", **{"@agent-session": "one"})
            self.apply(p, name)
            p["pane_title"] = "⠋ Brief"
            self.assertEqual(vtabs.window_info([p])["label"], "Cache invalidation")
            entries = vtabs.session_entries([p], {}, 1)
            for word in ("brief", "invalidation"):
                self.assertEqual(vtabs.search(entries, word)[0]["title"], "Cache invalidation")
            p["pane_title"] = "My title"
            self.assertEqual(vtabs.pane_label(p), "My title")
            p.update(pane_title="Brief", **{"@agent-session": "two"})
            self.assertEqual(vtabs.pane_label(p), "Brief")
            p.update(pane_current_command="fish", **{"@agent-session": "one"})
            self.assertEqual(vtabs.pane_label(p), "proj/")

    def test_gptme_console_script_without_status(self):
        ps = "100 1 Ss pts/2 bash\n101 100 S+ pts/2 python -E /bin/gptme-tui -r"
        agents = vtabs.pane_agents(ps, {"100": "%1"})
        p = pane(pane_current_command="python", pane_title="gptme: proj", agent_pid="101")
        self.assertIsNone(vtabs.harness(p))
        vtabs.apply_agents([p], agents)
        self.assertEqual(vtabs.harness(p), "gptme")
        self.apply(p, "gptme")
        self.assertEqual(vtabs.pane_label(p), "Cache invalidation")
        self.assertEqual(vtabs.harness(pane(pane_current_command="gptme-tui")), "gptme")
        self.assertFalse(vtabs.pane_agents(ps.replace("gptme-tui", "gptme-server"), {"100": "%1"}))

    def test_gptme_status_remote_and_old_cache(self):
        p = pane(pane_current_command="Python", state="working", pane_title="gptme - 🤔 generating - proj",
                 **{"@agent-harness": "gptme", "@agent-session": "one"})
        self.apply(p, "gptme")
        for value in ("gptme - 🛠️ running shell - proj", "gptme - proj", "gptme: proj"):
            p["pane_title"] = value
            self.assertEqual(vtabs.pane_label(p), "Cache invalidation")
        for layout, expected in [(vtabs.FIELDS, "Cache invalidation"), (vtabs.LEGACY_FIELDS, "gptme: proj")]:
            line = vtabs.SEP.join(p.get(f, "") for f in layout)
            remote, _ = vtabs.parse_remote(line, "box")
            self.assertEqual(vtabs.pane_label(remote[0]), expected)
        p["pane_title"] = "gptme: other"
        self.assertEqual(vtabs.pane_label(p), "gptme: other")

    def test_remote_default_hostname_is_a_local_placeholder(self):
        p = pane(pane_current_command="codex", pane_title="buildbox", **{"@agent-session": "one"})
        with patch.object(vtabs, "HOSTNAMES", {"buildbox"}):
            self.assertEqual(vtabs.native_label(p), "codex:proj")
            self.apply(p, "codex")
            self.assertEqual(vtabs.pane_label(p), "Cache invalidation")
        p["remote"] = "work"
        self.assertEqual(vtabs.pane_label(p), "Cache invalidation")
        p["pane_title"] = "Renamed"
        self.assertEqual(vtabs.pane_label(p), "Renamed")

    def test_remote_claude_launch_title(self):
        p = pane(pane_current_command="claude", pane_title="claude --resume", **{"@agent-session": "one"})
        with patch.object(vtabs, "claude_transcript_title", return_value="First turn"):
            self.apply(p, "claude")
            self.assertEqual(vtabs.pane_label(p), "Cache invalidation")
        with patch.object(vtabs, "claude_transcript_title", return_value="Renamed"):
            self.assertEqual(vtabs.pane_label(p), "Renamed")
        p["remote"] = "box"
        self.assertEqual(vtabs.pane_label(p), "Cache invalidation")
        p["pane_title"] = "✳ Renamed"
        self.assertEqual(vtabs.pane_label(p), "Renamed")

    def test_remote_wrapper_requires_foreground_harness_on_same_terminal(self):
        for name, cmd, tty, term in [("claude", "bash", "pts/2", "pts/2"), ("gptme", "python", "ttys001", "s001")]:
            p = pane(pane_current_command=name, pane_title="Brief", pane_tty="/dev/" + tty, agent_pid="101")
            self.apply(p, name)
            p["pane_current_command"] = cmd
            line = vtabs.SEP.join(p.get(f, "") for f in vtabs.FIELDS)
            evidence = f"agent\t{term}\t{name}\t101"
            for extra in ("", "agent\tpts/99\tclaude\t101", evidence + f"\nagent\t{term}\tagy\t102",
                          f"agent\t{term}\t{name}\t103", evidence):
                remote, _ = vtabs.parse_remote(line + "\n" + extra, "box")
                self.assertEqual(vtabs.pane_label(remote[0]) == "Cache invalidation", extra == evidence)

    def test_remote_statusless_python_needs_the_recorded_pid(self):
        p = pane(pane_current_command="gptme", pane_title="gptme: proj",
                 pane_tty="/dev/ttys001", agent_pid="101")
        self.apply(p, "gptme")
        p["pane_current_command"] = "python3.13"
        for pid, ok in [("101", True), ("102", False)]:
            line = vtabs.SEP.join(p.get(f, "") for f in vtabs.FIELDS)
            remote, _ = vtabs.parse_remote(line + "\nagent\ts001\trunner\t" + pid, "box")
            self.assertEqual(vtabs.pane_label(remote[0]) == "Cache invalidation", ok)
            self.assertEqual(bool(vtabs.session_entries(remote, {}, 1)), ok)
        for record in ("[]", "bad", json.dumps([[], 101, "proj", "No"])):
            p["@agent-topic"] = record
            line = vtabs.SEP.join(p.get(f, "") for f in vtabs.FIELDS)
            remote, _ = vtabs.parse_remote(line + "\nagent\ts001\trunner\t101", "box")
            self.assertIsNone(vtabs.harness(remote[0]))

    def test_same_pane_and_title_new_process_without_shell_integration(self):
        p = pane(pane_pid="100", pane_current_command="codex", pane_tty="/dev/pts/2")
        def scan(pid):
            ps = f"100 1 Ss pts/2 bash\n{pid} 100 S+ pts/2 codex"
            with patch.object(vtabs, "snapshot", return_value=[dict(p)]), patch.object(
                vtabs.subprocess, "run", return_value=types.SimpleNamespace(stdout=ps)
            ):
                return vtabs.live_panes()[0]
        with self.assertRaises(SystemExit):
            self.apply(p, "codex")
        first = scan("101")
        self.apply(first, "codex")
        self.assertEqual(vtabs.pane_label(first), "Cache invalidation")
        p["@agent-topic"] = first["@agent-topic"]
        self.assertEqual(vtabs.pane_label(scan("102")), "codex:proj")
        with patch.object(os, "getsid", return_value=100):
            self.assertEqual(vtabs.pane_label(p), "Cache invalidation")
        with patch.object(os, "getsid", side_effect=ProcessLookupError):
            self.assertEqual(vtabs.pane_label(p), "codex:proj")
        line = vtabs.SEP.join(p.get(f, "") for f in vtabs.FIELDS)
        for pid, title in [("101", "Cache invalidation"), ("102", "codex:proj")]:
            remote, _ = vtabs.parse_remote(line + "\nagent\tpts/2\tcodex\t" + pid, "box")
            self.assertEqual(vtabs.pane_label(remote[0]), title)

    def test_reject_bad_input(self):
        p = pane(pane_current_command="codex", pane_title="Brief")
        for name, title in [("agy", "Name"), ("codex", "a\tb"), ("codex", "a" * 81)]:
            with self.assertRaises(SystemExit):
                self.apply(p, name, title)
        for raw in ("oops", "{}", json.dumps(["codex", "", "Brief", "\x1b[31m"])):
            p["@agent-topic"] = raw
            self.assertEqual(vtabs.pane_label(p), "Brief")


class LayoutTests(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(
            vtabs.pane_label(pane(pane_title="✳ Tmux vertical tabs plugin")),
            "Tmux vertical tabs plugin",
        )
        # A shell's title is stale (last command): show the directory.
        self.assertEqual(
            vtabs.pane_label(pane(pane_current_command="fish", pane_title="git pull")),
            "proj/",
        )
        host = next(iter(vtabs.HOSTNAMES))
        self.assertEqual(vtabs.pane_label(pane(pane_title=host, pane_current_command="claude")), "claude:proj")
        self.assertEqual(
            vtabs.pane_label(pane(pane_current_command="ssh", pane_title="~ @ node1")),
            "~ @ node1",
        )

    def test_window_uses_most_urgent_pane_and_rolls_up(self):
        info = vtabs.window_info(
            [
                pane(pane_id="%0", sidebar=True),
                pane(pane_id="%1", pane_title="editor", state="idle"),
                pane(pane_id="%2", pane_active="0", pane_title="agent", state="blocked"),
            ]
        )
        self.assertEqual(
            info, {"pane": "%2", "label": "agent", "state": "blocked", "since": "", "extra": 1, "harness": None, "shell": False, "ref": ""}
        )
        self.assertIsNone(vtabs.window_info([pane(sidebar=True)]))

    def test_build_truncates_titles_and_marks_current(self):
        title = "Bob inventory, review, and self-improvement"
        panes = [
            pane(pane_id="%0", sidebar=True),
            pane(pane_id="%1", pane_title=title, state="working"),
            pane(
                window_id="@2",
                window_index="2",
                window_active="0",
                pane_id="%2",
                pane_title="Sound hooks",
                state="done",
            ),
        ]
        rows = vtabs.build(panes, panes[0], 32, 20)
        lines = text(rows)
        self.assertEqual(lines[0], " ▾ main                       ~")
        self.assertEqual(lines[1], "▌1 Bob inventory, review, an… ~")  # never wraps
        self.assertEqual(lines[2], " 2 Sound hooks                +")
        self.assertEqual([r[1] for r in rows], ["$0", "$0:@1", "$0:@2"])
        self.assertEqual([r[2] for r in rows], [False, True, False])
        for line in lines:
            self.assertLessEqual(len(line), 32)

    def test_wide_characters_truncate_by_terminal_cells(self):
        panes = [pane(pane_id="%0", sidebar=True), pane(pane_title="界" * 20, state="done")]
        lines = text(vtabs.build(panes, panes[0], 32, 20))
        for line in lines:
            self.assertLessEqual(vtabs.cells(line), 32)
        self.assertTrue(lines[1].endswith("+"))  # the badge survives
        self.assertEqual(lines[1].count("界"), 12)
        self.assertEqual(len(lines), 2)  # one row per window

    def test_pane_count_survives_truncation(self):
        def row(title):
            panes = [pane(pane_id="%0", sidebar=True), pane(pane_title=title, state="done", since="880"),
                     pane(pane_id="%2", pane_active="0"), pane(pane_id="%3", pane_active="0")]
            return text(vtabs.build(panes, panes[0], 32, 20, now=1000))[1]
        self.assertEqual(row("Short"), "▌1 Short +2                2m +")  # floats after the title
        self.assertEqual(row("A much longer title than fits"), "▌1 A much longer titl… +2  2m +")

    def test_linked_window_is_listed_in_each_session(self):
        panes = [
            pane(pane_id="%0", sidebar=True),
            pane(pane_id="%1", pane_title="shared"),
            pane(session_id="$1", session_name="b", pane_id="%0", sidebar=True),
            pane(session_id="$1", session_name="b", pane_id="%1", pane_title="shared"),
        ]
        rows = vtabs.build(panes, panes[0], 32, 20)
        self.assertEqual([r[1] for r in rows if r[1]], ["$0", "$0:@1", "$1", "$1:@1"])
        # The sidebar takes its context from the session viewing it.
        panes[0]["window_active"] = "0"
        self.assertEqual(vtabs.own_record(panes, "%0")["session_id"], "$1")
        self.assertNotIn("(+", "".join(text(rows)))

    def test_title_alone_does_not_make_a_sidebar(self):
        # Any program can set its title; sidebars are killed on toggle off.
        self.assertFalse(vtabs.is_sidebar(pane(pane_title="vtabs")))
        self.assertTrue(vtabs.is_sidebar(pane(**{"@vtabs": "1"})))
        start = "exec python3 /h/.tmux/vtabs.py /s render"
        self.assertTrue(vtabs.is_sidebar(pane(pane_start_command=start)))
        self.assertTrue(vtabs.is_sidebar(pane(pane_start_command=f'"{start}"')))
        for cmd in ["nvim vtabs.py", '"sleep 600 # vtabs.py"', "less vtabs.py.orig"]:
            self.assertFalse(vtabs.is_sidebar(pane(pane_start_command=cmd)), cmd)

    def test_selected_window_stays_in_view_when_overflowing(self):
        panes = [pane(window_id=f"@{i}", window_index=str(i), pane_id=f"%{10 + i}") for i in range(20)]
        panes.append(pane(pane_id="%0", window_id="@15", sidebar=True))
        rows = vtabs.build(panes, panes[-1], 32, 8)
        self.assertEqual(len(rows), 8)
        self.assertTrue(any(r[2] for r in rows))
        self.assertEqual(text(rows)[0], " …")
        self.assertEqual(text(rows)[-1], " …")

    def test_one_row_sidebar_keeps_selected_window(self):
        panes = [pane(pane_id="%0", sidebar=True), pane(pane_id="%1")]
        for focused in (False, True):
            with self.subTest(focused=focused):
                rows = vtabs.build(panes, panes[0], 32, 1, focused=focused)
                self.assertEqual(len(rows), 1)
                self.assertTrue(rows[0][2])

    def test_session_and_window_badges_share_a_column(self):
        for cols in (12, 32, 40):
            panes = [pane(pane_id="%0", sidebar=True), pane(state="done")]
            rows = vtabs.build(panes, panes[0], cols, 20)
            positions = [vtabs.cells(line.split("+")[0]) for line in text(rows) if "+" in line]
            self.assertEqual(positions, [cols - 2, cols - 2])

    def test_other_sessions_collapse_when_too_tall(self):
        panes = [pane(pane_id="%0", sidebar=True), pane(pane_id="%1")]
        for i in range(10):
            panes.append(
                pane(
                    session_id="$1",
                    session_name="work",
                    window_id=f"@{10 + i}",
                    window_index=str(i),
                    pane_id=f"%{10 + i}",
                    state="blocked" if i == 3 else "",
                )
            )
        lines = text(vtabs.build(panes, panes[0], 32, 6))
        self.assertEqual(lines[-1], " ▸ work  10w                  !")
        self.assertEqual(len(lines), 4)
        self.assertEqual(len(vtabs.build(panes, panes[0], 32, 2)), 2)


class HarnessTests(unittest.TestCase):
    def test_version_named_program_is_identified_by_its_argv(self):
        # Under a shell (pid 101 below 100), or the pane's own process.
        for ps in ("100 1 Ss ttys001 -fish\n101 100 S+ ttys001 {} --resume", "100 1 Ss+ ttys001 {} --resume"):
            for argv0, name in [
                ("claude", "claude"), ("/x/bin/codex", "codex"), ("othertool", None),
                ("/u/share/claude/versions/2.1.354", "claude"), ("/u/share/other/versions/2.1.354", None),
            ]:
                p = pane(pane_current_command="2.1.354", state="working")
                vtabs.apply_agents([p], vtabs.pane_agents(ps.format(argv0), {"100": "%1"}))
                self.assertEqual(vtabs.harness(p), name)
                self.assertEqual(p["pane_current_command"], name or "2.1.354")
        # Remote: the poll's scan, run on what ps prints there...
        with tempfile.TemporaryDirectory() as tmp:
            for name, out in [
                ("ps", "s001 S+ 101 claude\ns002 S+ 102 /u/share/claude/versions/2.1.354\n"
                       "s003 S+ 103 /u/share/other/versions/2.1.354\ns004 S 104 claude"),
                ("tmux", ""),
            ]:
                Path(tmp, name).write_text(f"#!/bin/sh\ncat <<'E'\n{out}\nE\n")
                Path(tmp, name).chmod(0o755)
            got = subprocess.run(["sh", "-c", vtabs.poll_command()], capture_output=True, text=True,
                                 env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}).stdout
        self.assertEqual([r for r in got.splitlines() if r], ["agent\ts001\tclaude\t101", "agent\ts002\tclaude\t102"])
        # ...is matched to the pane by its terminal.
        p = pane(pane_current_command="2.1.354", pane_tty="/dev/ttys001")
        line = vtabs.SEP.join(p.get(f, "") for f in vtabs.FIELDS)
        for extra, name in [("agent\ts001\tclaude\t101", "claude"), ("agent\ts002\tclaude\t101", None), ("", None)]:
            remote, _ = vtabs.parse_remote(line + "\n" + extra, "box")
            self.assertEqual(vtabs.harness(remote[0]), name)

    def test_each_harness_has_its_mark(self):
        def row(**kw):
            p = pane(pane_title="✳ Task", state="working", since="990", **kw)
            return vtabs.build([p], p, 40, 5, now=1000)[1][0]

        for command, glyph, colour in [("claude", "✳", 173), ("agy", "✦", 75), ("codex", "◎", 252)]:
            segs = row(pane_current_command=command)
            self.assertIn((" " + glyph, f"38;5;{colour}"), segs, command)
            self.assertEqual("".join(t for t, _ in segs).count(glyph), 1)  # the title's ✳ is stripped
        # gptme runs as python: its OSC 7501 bridge tags the pane.
        self.assertIn((" ◆", "38;5;114"), row(pane_current_command="Python", **{"@agent-harness": "gptme"}))
        # Anything else: no mark, the row as before.
        self.assertEqual(len(row(pane_current_command="vim")), len(row(pane_current_command="claude")) - 1)
        self.assertEqual(cells_of(row(pane_current_command="claude")), 40 - 1)  # same width
        # A leftover tag: not at a shell, and not over a running agent's own name.
        self.assertIsNone(vtabs.harness(pane(pane_current_command="fish", **{"@agent-harness": "gptme"})))
        self.assertEqual(vtabs.harness(pane(pane_current_command="claude", **{"@agent-harness": "gptme"})), "claude")
        self.assertIn("@agent-harness", vtabs.AGENT_OPTIONS)  # dropped with stale agent state
        self.assertIn("@agent-ask", vtabs.AGENT_OPTIONS)
        # A tag left behind with no agent state (e.g. vim after gptme): no mark.
        self.assertIsNone(vtabs.harness(pane(pane_current_command="vim", **{"@agent-harness": "gptme"})))
        self.assertEqual(vtabs.harness(pane(pane_current_command="Python", state="working",
                                            **{"@agent-harness": "gptme"})), "gptme")  # fmt: skip
        # ...nor over a program that cannot be gptme (gptme killed, then `; vim`).
        self.assertIsNone(vtabs.harness(pane(pane_current_command="vim", state="working",
                                             **{"@agent-harness": "gptme"})))  # fmt: skip
        # Hidden sidebars repaint when only the mark changes.
        a = pane(pane_title="✳ Task", pane_current_command="claude")
        self.assertNotEqual(vtabs.shown_signature([a], {}, [], {}, 1000),
                            vtabs.shown_signature([dict(a, pane_current_command="codex")], {}, [], {}, 1000))
        # ...also on a remote row (title unchanged, claude -> less).
        r = remote_pane(pane_title="✳ Task", pane_current_command="claude")
        view = lambda rp: {"$0:@1": {"host": "box", "session": "main", "panes": [rp]}}  # noqa: E731
        self.assertNotEqual(vtabs.shown_signature([], view(r), [], {}, 1000),
                            vtabs.shown_signature([], view(dict(r, pane_current_command="less")), [], {}, 1000))

    def test_narrow_rows_keep_the_state_glyph(self):
        p = pane(pane_title="✳ Task", pane_current_command="claude", state="blocked", since="900")
        for cols in range(13, 22):  # (12 overflows on master too: label minimum)
            segs = vtabs.build([p], p, cols, 5, now=1000)[1][0]
            self.assertLessEqual(cells_of(segs), cols, cols)
            self.assertEqual(segs[-1][0], "!", cols)


def cells_of(segs):
    return sum(vtabs.cells(t) for t, _ in segs)


class AgeAndSeenTests(unittest.TestCase):
    def test_age_format(self):
        now = 100_000
        cases = [("", ""), ("x", ""), (0, "now"), (59, "now"), (120, "2m"),
                 (3599, "59m"), (3700, "1h"), (90_000, "1d"), (-5, "now")]
        for ago, want in cases:
            since = str(now - ago) if isinstance(ago, int) else ago
            self.assertEqual(vtabs.age(since, now), want, ago)

    def test_row_shows_age_before_glyph(self):
        panes = [pane(pane_title="✳ Fix the thing", state="done", since="880")]
        rows = text(vtabs.build(panes, panes[0], 32, 20, now=1000))
        self.assertEqual(rows[1], "▌1 Fix the thing           2m +")
        # No state, no age column: the label keeps the full width.
        panes = [pane(pane_title="✳ Fix the thing")]
        self.assertEqual(text(vtabs.build(panes, panes[0], 32, 20))[1], "▌1 Fix the thing")

    def test_long_waiting_counts_as_done(self):
        now = int(time.time())
        fresh = pane(state="waiting", since=str(now - 60))
        stale = pane(state="waiting", since=str(now - vtabs.waiting_max() - 5))
        self.assertEqual((vtabs.state_of(fresh), vtabs.state_of(stale)), ("waiting", "done"))
        self.assertFalse(vtabs.unseen(dict(fresh, sidebar=False)))
        self.assertTrue(vtabs.unseen(dict(stale, sidebar=False)))
        self.assertEqual(vtabs.latest_window([stale]), "$0:@1")
        stale["@agent-seen"] = stale["@agent-state-since"]
        self.assertEqual(vtabs.state_of(stale), "seen")

    def test_expire_rearms_when_the_limit_was_raised(self):
        calls = []
        fake = lambda *a, check=False: calls.append(a) or subprocess.CompletedProcess(a, 0, "1800", "")  # noqa: E731
        since = str(int(time.time()) - 700)  # past the default 600, not 1800
        with unittest.mock.patch.object(vtabs, "tmux", fake), \
                unittest.mock.patch.object(vtabs, "SOCKET", "/s"):
            vtabs.expire("%3", since)
        self.assertEqual([c[0] for c in calls], ["show-options", "run-shell"])
        self.assertRegex(calls[1][2], rf"^sleep 1\d\d\d && python3 .* expire %3 {since}$")
        calls.clear()
        with unittest.mock.patch.object(vtabs, "tmux", fake):
            vtabs.expire("%3; kill-server", since)  # not a pane id: ignored
        self.assertEqual(calls, [])

    def test_seen_done_dims_and_loses_to_unseen(self):
        seen = pane(pane_id="%1", state="done", since="5", seen="5")
        fresh = pane(pane_id="%2", pane_active="0", state="done", since="9", seen="5")
        self.assertEqual(vtabs.state_of(seen), "seen")
        self.assertEqual(vtabs.state_of(fresh), "done")
        self.assertEqual(vtabs.window_info([seen])["state"], "seen")
        info = vtabs.window_info([seen, fresh])
        self.assertEqual((info["state"], info["since"]), ("done", "9"))
        # Seen beats nothing but idle; the glyph stays "+", only dimmer.
        self.assertEqual(vtabs.rollup(["idle", "seen"]), "seen")
        self.assertEqual(vtabs.BADGES["seen"][0], vtabs.BADGES["done"][0])

    def test_session_order_puts_named_sessions_first(self):
        panes = [
            pane(session_name=s, window_id=w, pane_id=p)
            for s, w, p in (("aw", "@1", "%1"), ("fleet", "@2", "%2"), ("goldfish", "@3", "%3"),
                            ("goldfish", "@4", "%4"), ("main", "@5", "%5"), ("zz", "@6", "%6"))
        ]

        def order(spec):
            return [p["pane_id"] for p in vtabs.session_order(panes, spec)]

        self.assertEqual(order(""), ["%1", "%2", "%3", "%4", "%5", "%6"])
        # Named first, in the given order; the rest by name; windows keep theirs.
        self.assertEqual(order("goldfish main fleet"), ["%3", "%4", "%5", "%2", "%1", "%6"])
        self.assertEqual(order(" goldfish,  nosuch main,goldfish "), ["%3", "%4", "%5", "%1", "%2", "%6"])

    def test_a_turn_that_asked_shows_until_the_next_turn(self):
        asked = pane(state="done", since="5", **{"@agent-ask": "5"})
        self.assertEqual(vtabs.state_of(asked), "asks")
        # Looked at but not answered: still waiting on you.
        self.assertEqual(vtabs.state_of({**asked, "@agent-seen": "5"}), "asks")
        # Its own background work still running: the question still stands.
        self.assertEqual(vtabs.state_of({**asked, "@agent-state": "waiting"}), "asks")
        # A mark from an earlier turn lapses by itself.
        self.assertEqual(vtabs.state_of({**asked, "@agent-state-since": "9"}), "done")
        self.assertEqual(vtabs.state_of({**asked, "@agent-state": "working", "@agent-state-since": "9"}), "working")
        # It outranks working/done in a window, and is drawn bright.
        self.assertEqual(vtabs.rollup(["done", "working", "asks"]), "asks")
        self.assertEqual(vtabs.rollup(["asks", "blocked"]), "blocked")
        self.assertEqual(vtabs.BADGES["asks"][0], "?")
        self.assertIn("asks", vtabs.ATTENTION)
        self.assertEqual(vtabs.window_info([asked])["state"], "asks")
        # prefix+g reaches a question while its turn still waits on background
        # work; once shown it moves on, and the "?" stays.
        waiting = pane(window_id="@2", pane_id="%2", state="waiting", since=str(int(time.time())),
                       **{"@agent-ask": str(int(time.time()))})
        self.assertTrue(vtabs.unseen(waiting))
        self.assertEqual(vtabs.latest_window([waiting]), "$0:@2")
        looked = {**waiting, "@agent-seen": waiting["@agent-state-since"]}
        self.assertFalse(vtabs.unseen(looked))
        self.assertEqual(vtabs.state_of(looked), "asks")

    def test_jump_latest_skips_the_current_window(self):
        panes = [
            pane(window_id="@1", pane_id="%1", state="blocked", since="90"),
            pane(window_id="@2", pane_id="%2", window_index="2", state="done", since="50"),
        ]
        calls = []
        fake = lambda *a, check=False: calls.append(a) or subprocess.CompletedProcess(a, 0, "", "")  # noqa: E731
        with unittest.mock.patch.object(vtabs, "tmux", fake):
            target = vtabs.jump_latest(panes, "$0:@1")
        self.assertEqual(target, "$0:@2")
        marked = [c[c.index("-t") + 1] for c in calls if c[0] == "set-option"]
        self.assertEqual(marked, ["%1", "%2"])  # current marked, then the target

    def test_latest_window_picks_newest_attention(self):
        panes = [
            pane(window_id="@1", pane_id="%1", state="done", since="50", seen="50"),
            pane(window_id="@2", pane_id="%2", window_index="2", state="blocked", since="40"),
            pane(window_id="@3", pane_id="%3", window_index="3", state="done", since="30"),
            pane(window_id="@4", pane_id="%4", window_index="4", state="working", since="90"),
        ]
        self.assertEqual(vtabs.latest_window(panes), "$0:@2")
        panes[2]["@agent-state-since"] = "60"
        self.assertEqual(vtabs.latest_window(panes), "$0:@3")
        self.assertIsNone(vtabs.latest_window(panes[:1] + panes[3:]))
        # A visited blocked pane is skipped (it stays bright: state unchanged),
        # so the walk reaches the older unseen finish.
        panes[2]["@agent-state-since"] = "30"
        panes[1]["@agent-seen"] = "40"
        self.assertEqual(vtabs.state_of(panes[1]), "blocked")
        self.assertEqual(vtabs.latest_window(panes), "$0:@3")

    def test_remote_titles_unwrapped(self):
        for title, want in [
            ("[box:plan] ✳ Architecture and sync (/home/u/proj)", "Architecture and sync"),
            ('0:1:claude - "✳ Review the docs" ', "Review the docs"),
            ("[x:y] plain title", "plain title"),
            # Only the outer wrapper: the inner title keeps its own [tag].
            ('0:1:claude - "[draft] Fix login"', "[draft] Fix login"),
        ]:
            got = vtabs.pane_label(pane(pane_current_command="ssh", pane_title=title))
            self.assertEqual(got, want)
        # Only ssh-like panes: a local title in brackets is left alone.
        self.assertEqual(vtabs.pane_label(pane(pane_title="[wip] thing")), "[wip] thing")


class SeenTests(unittest.TestCase):
    def run_mark(self, panes, shown=None, clients=""):
        calls = []

        def fake(*args, check=False):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, clients, "")

        with unittest.mock.patch.object(vtabs, "tmux", fake):
            vtabs.mark_seen(panes, shown)
        return calls

    def test_marks_only_unseen_done_in_shown_windows(self):
        panes = [
            pane(window_id="@1", pane_id="%1", state="done", since="9"),
            pane(window_id="@1", pane_id="%2", state="done", since="9", seen="9"),
            pane(window_id="@1", pane_id="%3", state="working", since="9"),
            pane(window_id="@2", pane_id="%4", state="done", since="7"),
        ]
        (call,) = self.run_mark(panes, {"@1"})
        self.assertEqual(
            call,
            ("set-option", "-p", "-t", "%1", "@agent-seen", "9", ";", "refresh-client", "-S"),
        )
        # Nothing unseen: tmux is not asked anything.
        self.assertEqual(self.run_mark(panes[1:3]), [])

    def test_needs_a_focused_client(self):
        panes = [pane(window_id="@1", pane_id="%1", state="done", since="9")]
        calls = self.run_mark(panes, clients="attached,UTF-8\t@1\n")
        self.assertEqual([c[0] for c in calls], ["list-clients"])
        calls = self.run_mark(panes, clients="attached,focused,UTF-8\t@1\n")
        self.assertEqual([c[0] for c in calls], ["list-clients", "set-option"])


WIDGET = ROOT / "home/.tmux/vtabs-widget.py"


def remote_pane(**kw):
    p = pane(**kw)
    p["remote"] = "box"
    return p


class RemoteTests(unittest.TestCase):
    def test_ssh_target_keeps_how_the_pane_connects(self):
        for argv, want in [
            ("ssh erb-main3", ("erb-main3", ("--", "erb-main3"))),
            ("ssh -t bob tmux attach", ("bob", ("--", "bob"))),
            ("ssh -p 2222 -i key user@box.example -- tmux",
             ("box.example", ("-p", "2222", "-i", "key", "--", "user@box.example"))),
            ("ssh -o ControlMaster=no -J jump host",
             ("host", ("-o", "ControlMaster=no", "-J", "jump", "--", "host"))),
            ("ssh -L 8080:localhost:80 -N -At -p2200 me@h",
             ("h", ("-A", "-p", "2200", "--", "me@h"))),  # forwards, -N, -t dropped
            ("ssh -v", None),
            ("ssh -Atp 2222 host", ("host", ("-A", "-p", "2222", "--", "host"))),
            ("ssh -vL 8080:localhost:80 host", ("host", ("-v", "--", "host"))),
        ]:  # fmt: skip
            self.assertEqual(vtabs.ssh_target(argv.split()), want, argv)
        # Same host, different user or port: separate caches.
        a = vtabs.conn_key("h", ("--", "me@h"))
        self.assertNotEqual(a, vtabs.conn_key("h", ("--", "you@h")))
        self.assertTrue(a.startswith("h-"))
        cmd = vtabs.ssh_command(("-p", "2222", "--", "u@h"), "tmux ls")
        self.assertEqual(cmd[-5:], ["-p", "2222", "--", "u@h", "tmux ls"])
        self.assertLess(cmd.index("BatchMode=yes"), cmd.index("-p"))  # ours win
        self.assertIn("RemoteCommand=none", cmd)  # auto-attach Host entries

    def test_remote_session_from_title(self):
        for title, session in [
            ("[bob-operator:erbot] ✳ Bob operator loop (/home/u)", "bob-operator"),
            ('bob-cost:0:claude - "✳ Bob cost page"', "bob-cost"),
            ('0:1:claude - "✳ Readings"', "0"),
            ("✳ local title", None),
        ]:
            self.assertEqual(vtabs.remote_session(title), session, title)

    def test_remote_rows_nest_attached_session_and_group_others_at_bottom(self):
        local = pane(pane_current_command="ssh", pane_title="[work:1] x")
        rpanes = [
            remote_pane(session_name="work", window_id="@5", window_index="1",
                        pane_title="✳ Remote task", state="done", since="900"),
            remote_pane(session_name="work", window_id="@6", window_index="2", pane_id="%9",
                        pane_title="⠂ Busy one", pane_current_command="claude"),
            remote_pane(session_name="other", window_id="@7", window_index="1", pane_id="%8",
                        state="blocked", since="950"),
        ]  # fmt: skip
        remotes = {key(local): {"host": "box", "session": "work", "panes": rpanes}}
        rows = vtabs.build([local], local, 40, 20, now=1000, remotes=remotes)
        lines = text(rows)
        self.assertIn("↳1 Remote task", lines[2])
        self.assertTrue(lines[2].endswith("1m +"))
        self.assertIn("↳2 ✳ Busy one", lines[3])  # a Claude Code pane: its star  # inferred working from the spinner
        self.assertTrue(lines[3].endswith("~"))
        # The host's other sessions: one group at the bottom, not per ssh window.
        self.assertEqual(lines[4], "")
        self.assertRegex(lines[5], r"^ ▾ ⇄ box +!$")
        self.assertRegex(lines[6], r"^   other  1w +!$")
        self.assertEqual(len(lines), 7)
        self.assertEqual(rows[5][1], None)
        # The local ssh window shows the attached remote session's state,
        # and so does its session header, whether or not the list fits.
        self.assertTrue(lines[1].endswith("~"))
        self.assertTrue(lines[0].endswith("~"))
        self.assertEqual(rows[2][1], f"remote|box|work|@5|{key(local)}")
        # No answer from the host.
        remotes[key(local)]["panes"] = None
        self.assertIn("box: …", text(vtabs.build([local], local, 40, 20, remotes=remotes))[2])
        remotes[key(local)]["failed"] = True
        self.assertIn("box: no answer", text(vtabs.build([local], local, 40, 20, remotes=remotes))[2])

    def test_other_remote_sessions_listed_once_per_server(self):
        # Two ssh windows into one host, a third into another; a lost one.
        a = pane(pane_id="%1", window_id="@1", pane_current_command="ssh")
        b = pane(pane_id="%2", window_id="@2", window_index="2", pane_current_command="ssh")
        c = pane(pane_id="%3", window_id="@3", window_index="3", pane_current_command="ssh")
        host = [
            remote_pane(session_name="work", window_id="@5", pane_pid="105"),
            remote_pane(session_name="erb", window_id="@6", pane_id="%6", pane_pid="106"),
            remote_pane(session_name="scout", window_id="@7", pane_id="%7", pane_pid="107",
                        state="done", since="1"),
            remote_pane(session_name="scout", window_id="@8", pane_id="%8", pane_pid="108"),
        ]  # fmt: skip
        other = [remote_pane(session_name="ops", window_id="@9", pane_id="%9", pane_pid="9")]
        remotes = {
            key(a): {"host": "box", "conn": ("--", "box"), "session": "work", "panes": host},
            # Another way (an alias) to reach the same server: its own, slightly older poll.
            key(b): {"host": "box-alias", "conn": ("-A", "--", "me@box-alias"), "session": "erb",
                     "panes": host[1:]},
            key(c): {"host": "gone", "session": "ops", "panes": other, "lost": True},
        }  # fmt: skip
        self.assertEqual(vtabs.remote_elsewhere(remotes), {"box": {"scout": (2, "done")}})
        lines = text(vtabs.build([a, b, c], a, 40, 30, now=1000, remotes=remotes))
        self.assertEqual(sum("scout" in line for line in lines), 1)
        self.assertFalse(any("▾ ⇄ gone" in line for line in lines))  # lost: no fresh poll
        # Collapsed (overflow): the host header alone, with a session count.
        lines = text(vtabs.build([a, b, c], a, 40, 10, now=1000, remotes=remotes))
        self.assertTrue(any(re.match(r"^ ▸ ⇄ box  1s +\+$", line) for line in lines), lines)
        # Same host name, a separate server (no shared process): its own group.
        d = pane(pane_id="%4", window_id="@4", window_index="4", pane_current_command="ssh")
        theirs = [
            remote_pane(session_name="work", window_id="@5", pane_pid="205"),  # same ids
            remote_pane(session_name="scout", window_id="@7", pane_id="%7", pane_pid="207"),
        ]
        two = {
            key(a): {"host": "box", "conn": ("--", "me@box"), "session": "work", "panes": host},
            key(d): {"host": "box", "conn": ("--", "you@box"), "session": "scout", "panes": theirs},
        }
        self.assertEqual(vtabs.remote_elsewhere(two), {
            "me@box": {"erb": (1, ""), "scout": (2, "done")},
            "you@box": {"work": (1, "")},
        })
        # Same destination, separate servers (e.g. -p 2222): both kept.
        two[key(d)]["conn"] = ("-p", "2222", "--", "me@box")
        self.assertEqual(set(vtabs.remote_elsewhere(two)), {"me@box", "me@box (2)"})
        # A session only the alias's (fresher) poll has is listed too.
        remotes[key(b)]["panes"] = host[1:] + [
            remote_pane(session_name="new", window_id="@20", pane_id="%20", pane_pid="120")
        ]
        self.assertEqual(set(vtabs.remote_elsewhere(remotes)["box"]), {"scout", "new"})

    def test_ssh_window_is_labelled_by_host_and_session(self):
        local = pane(pane_current_command="ssh", pane_title="[work:1] ✳ Some remote title")
        rp = remote_pane(session_name="work", window_id="@5", pane_title="✳ Remote task")
        remotes = {key(local): {"host": "box", "session": "work", "panes": [rp]}}
        rows = vtabs.build([local], local, 40, 20, remotes=remotes)
        self.assertIn("⇄ box · work", text(rows)[1])
        self.assertIn(vtabs.REMOTE_SGR["live"], rows[1][0][2][1])  # host colour

    def fake_options(self, store):
        """A tmux stand-in applying set-option (incl. vtabs.set_if) to `store`."""
        cas = re.compile(r"^#\{\?#\{==:#\{(.+?)\},(.*?)\},(.*?),#\{(.+)\}\}$")

        def tmux(*args):
            cmd = []
            for arg in (*args, ";"):
                if arg != ";":
                    cmd.append(arg)
                    continue
                if cmd[:2] == ["set-option", "-pF"]:
                    cond, expect, new, _ = cas.match(cmd[5]).groups()
                    if store.get(cond, "") == expect:
                        store[cmd[4]] = new
                elif cmd[:2] == ["set-option", "-p"]:
                    store[cmd[4]] = cmd[5]
                elif cmd[:2] == ["set-option", "-pu"]:
                    store.pop(cmd[4], None)
                cmd = []

        return tmux

    def lost_fixture(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        rp = remote_pane(session_name="work", window_id="@5", pane_title="✳ Remote task",
                         state="done", since="900")
        local = pane(pane_pid="10", pane_current_command="fish", pane_title="fish", history_size="10",
                     history_bytes="100", cursor_y="5", cursor_x="0", **{"@vtabs-ssh": "box|box-k|work"})
        patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}).start()
        self.addCleanup(patch.stopall)
        cache = vtabs.cache_dir()
        cache.mkdir(parents=True)
        (cache / "remote-box-k.tsv").write_text(vtabs.SEP.join(rp.get(f, "") for f in vtabs.FIELDS) + "\n")
        os.utime(cache / "remote-box-k.tsv", (0, 0))  # long stale: still shown
        return local

    def test_disconnected_host_keeps_dim_tree_until_pane_is_used(self):
        local = self.lost_fixture()
        patch.object(vtabs, "tmux", self.fake_options(local)).start()
        r = vtabs.Remotes()

        def view(now, **kw):
            local.update(kw)
            return r.view([local], now).get(key(local))

        info = view(1000)  # first seen disconnected: remember the screen
        self.assertEqual(local["@vtabs-ssh-lost"], "1000 1000 0 32x20 fish 10 100 5 0")
        self.assertTrue(info["lost"])
        self.assertEqual([p["window_id"] for p in info["panes"]], ["@5"])
        # The tree is kept as it was, even while another pane connected the
        # same way keeps updating the host's cache.
        (vtabs.cache_dir() / "remote-box-k.tsv").write_text("")
        self.assertEqual([p["window_id"] for p in view(1000)["panes"]], ["@5"])
        view(1001, cursor_y="6")  # the prompt settling
        self.assertEqual(local["@vtabs-ssh-lost"], "1000 1000 0 32x20 fish 10 100 6 0")
        self.assertTrue(view(1060)["lost"])  # baseline after settling
        self.assertEqual(local["@vtabs-ssh-lost"], "1000 1000 1 32x20 fish 10 100 6 0")
        # A resize reflows the grid: a new baseline, not the pane being used.
        self.assertTrue(view(1070, pane_width="40", history_size="8", cursor_y="9")["lost"])
        self.assertEqual(local["@vtabs-ssh-lost"], "1000 1070 0 40x20 fish 8 100 9 0")
        self.assertTrue(view(1071, cursor_y="7")["lost"])  # prompt redrawn after it
        self.assertTrue(view(1080)["lost"])
        # Still the tree kept at the first sighting, not the emptied host cache.
        self.assertEqual([p["window_id"] for p in view(1080)["panes"]], ["@5"])
        rows = vtabs.build([local], local, 40, 20, now=1080, remotes={key(local): info})
        lines = text(rows)
        self.assertIn("⇄ box · work", lines[1])
        self.assertFalse(lines[0].endswith("+") or lines[1].endswith("+"))  # no stale state
        self.assertIn("box: disconnected", lines[2])
        self.assertIn("Remote task", lines[3])
        self.assertEqual([r[1] for r in rows[2:]], [None, None])  # not clickable
        self.assertIsNone(view(1081, cursor_x="9"))  # typing at the prompt: used again
        self.assertEqual((local["@vtabs-ssh"], local["@vtabs-ssh-lost"]), ("", ""))
        self.assertIsNone(view(1090))  # and stays forgotten
        # Reconnecting tags the pane afresh and drops the lost mark.
        r.hosts = {local["pane_pid"]: ("box", ("--", "box"))}
        local.update(pane_current_command="ssh", pane_title="[work:1] x", **{"@vtabs-ssh-lost": "1 x"})
        self.assertFalse(r.view([local], 1091)[key(local)].get("lost"))
        self.assertEqual(local["@vtabs-ssh"].split("|")[0::2], ["box", "work"])
        self.assertNotIn("@vtabs-ssh-lost", local)

    def test_poll_verified_session_survives_stale_poll_and_restart(self):
        local = self.lost_fixture()
        local.update(pane_current_command="ssh", pane_title="[work] vim")
        conn = ("--", "box")
        ckey = vtabs.conn_key("box", conn)
        cache = vtabs.cache_dir() / f"remote-{ckey}.tsv"
        cache.write_text((vtabs.cache_dir() / "remote-box-k.tsv").read_text())
        os.utime(cache, (1000, 1000))
        patch.object(vtabs, "tmux", self.fake_options(local)).start()

        def view(now, argv_session=None):
            # A new sidebar must recover the evidence from the pane options.
            r = vtabs.Remotes()
            r.hosts = {local["pane_pid"]: ("box", conn)}
            r.argv_sessions = {local["pane_pid"]: argv_session}
            return r.view([local], now)[key(local)]

        self.assertEqual(view(1000, "ops")["session"], "work")
        self.assertEqual(view(1000 + vtabs.REMOTE_STALE + 1, "ops")["session"], "work")
        self.assertEqual(local["@vtabs-ssh"], f"box|{ckey}|work")
        local["pane_current_command"] = "fish"
        lost = vtabs.Remotes().view([local], 1100)[key(local)]
        self.assertTrue(lost["lost"])
        self.assertEqual(lost["session"], "work")
        # Evidence for work must not bless a legacy name or a different
        # connection, nor should clearing the old tag leave usable evidence.
        for tag in (f"box|{ckey}|No Name", "box|other-key|work", ""):
            with self.subTest(tag=tag):
                local.update(pane_current_command="ssh", pane_title="[No Name] - VIM",
                             **{"@vtabs-ssh": tag, "@vtabs-ssh-verified": f"box|{ckey}|work"})
                self.assertIsNone(view(1100)["session"])
                self.assertEqual(local["@vtabs-ssh-verified"], "")

    def test_sparse_observation_takes_a_baseline_before_counting_use(self):
        # No client attached: hidden sidebars look every HIDDEN_EVERY seconds.
        local = self.lost_fixture()
        patch.object(vtabs, "tmux", self.fake_options(local)).start()
        r = vtabs.Remotes()
        r.view([local], 1000)  # ssh just exited; the prompt is drawn after this
        local["cursor_y"] = "6"
        self.assertTrue(r.view([local], 1030)[key(local)]["lost"])  # baseline, not use
        local["cursor_y"] = "7"
        self.assertEqual(r.view([local], 1060), {})  # now it is use

    def test_program_started_while_settling_is_use(self):
        local = self.lost_fixture()
        patch.object(vtabs, "tmux", self.fake_options(local)).start()
        r = vtabs.Remotes()
        r.view([local], 1000)
        self.assertTrue(r.view([dict(local, pane_current_command="fish")], 1001)[key(local)]["lost"])
        self.assertEqual(r.view([dict(local, pane_current_command="vim")], 1001), {})
        # Already running when first seen: `ssh box; vim`.
        local = self.lost_fixture()
        local["pane_id"], local["pane_current_command"] = "%7", "vim"
        patch.object(vtabs, "tmux", self.fake_options(local)).start()
        r = vtabs.Remotes()
        self.assertTrue(r.view([local], 2000)[key(local)]["lost"])
        self.assertEqual(r.view([local], 2003), {})

    def test_sidebar_with_an_older_snapshot_cannot_drop_the_tree(self):
        local = self.lost_fixture()
        store = dict(local)
        patch.object(vtabs, "tmux", self.fake_options(store)).start()
        old = dict(local)  # sidebar A's snapshot, before the prompt redraw
        vtabs.Remotes().view([dict(store)], 1000)  # first sighting
        new = dict(store, cursor_y="6")  # sidebar B, after the redraw
        vtabs.Remotes().view([new], 1000)
        self.assertEqual(store["@vtabs-ssh-lost"], "1000 1000 0 32x20 fish 10 100 6 0")
        old["@vtabs-ssh-lost"] = "1000 1000 0 32x20 fish 10 100 5 0"  # what A read earlier
        vtabs.Remotes().view([old], 1000)  # A's late write must not land
        self.assertEqual(store["@vtabs-ssh-lost"], "1000 1000 0 32x20 fish 10 100 6 0")
        vtabs.Remotes().view([dict(store, cursor_y="6")], 1005)  # settled baseline
        # Settled: the real screen still matches, so the tree stays.
        self.assertTrue(vtabs.Remotes().view([dict(store, cursor_y="6")], 1010)[key(local)]["lost"])
        # A's stale view after settling must not clear it either.
        vtabs.Remotes().view([old], 1010)
        self.assertEqual(store["@vtabs-ssh"], "box|box-k|work")

    def test_shown_remote_window_is_the_selection(self):
        local = pane(pane_current_command="ssh", pane_title="[work:2] x")
        rpanes = [
            remote_pane(session_name="work", window_id="@5", window_index="1", window_active="0",
                        pane_title="✳ One"),
            remote_pane(session_name="work", window_id="@6", window_index="2", pane_id="%9",
                        window_active="1", pane_title="✳ Two"),
            remote_pane(session_name="other", window_id="@7", window_index="1", pane_id="%8",
                        window_active="1"),
        ]  # fmt: skip
        remotes = {key(local): {"host": "box", "session": "work", "panes": rpanes}}
        rows = vtabs.build([local], local, 40, 20, remotes=remotes)
        self.assertEqual([r[2] for r in rows[:4]], [False, "parent", False, True])
        self.assertIn("Two", text(rows)[3])
        frame = vtabs.paint(rows, 40, False)
        self.assertIn("48;5;236", frame)  # the parent's softer background
        # Another window shown: nothing under the ssh window is highlighted.
        other = pane(window_id="@2", window_index="2", pane_id="%2", sidebar=True, window_active="0")
        rows = vtabs.build([local, other], other, 40, 20, remotes=remotes)
        self.assertFalse(any(r[2] for r in rows[1:5]))
        # Unknown remote state: the ssh window itself is the selection.
        remotes[key(local)]["panes"] = None
        rows = vtabs.build([local], local, 40, 20, remotes=remotes)
        self.assertIs(rows[1][2], True)

    def mixed(self, focus):
        """A window with a local agent (%1), an ssh pane (%2) and a sidebar."""
        side = pane(pane_id="%0", sidebar=True, pane_active="0")
        agent = pane(pane_id="%1", pane_current_command="claude", pane_title="✳ Local task",
                     state="done", since="940", pane_active="0")
        ssh = pane(pane_id="%2", pane_current_command="ssh", pane_title="[work:2] x", pane_active="0")
        {"side": side, "agent": agent, "ssh": ssh}[focus]["pane_active"] = "1"
        rpanes = [
            remote_pane(session_name="work", window_id="@5", window_index="1", window_active="0",
                        pane_title="✳ One", state="blocked", since="980"),
            remote_pane(session_name="work", window_id="@6", window_index="2", pane_id="%9",
                        window_active="1", pane_title="✳ Two"),
        ]  # fmt: skip
        info = {"host": "box", "session": "work", "panes": rpanes, "pane": "%2"}
        return [side, agent, ssh], {key(side): info}

    def test_local_agent_beside_ssh_keeps_its_row_and_names_the_host(self):
        panes, remotes = self.mixed("agent")
        rows = vtabs.build(panes, panes[0], 40, 20, now=1000, remotes=remotes)
        lines = text(rows)
        self.assertTrue(lines[0].endswith("!"))  # the remote agent's state counts too
        self.assertIn("1 ✳ Local task", lines[1])
        self.assertNotIn("+1", lines[1])  # the ssh pane is the host line below
        self.assertEqual(lines[2], "  ⇄ box · work")
        self.assertIn("↳1 One", lines[3])
        # The focused local agent is the selection, the remote window beside it softer.
        self.assertEqual([r[2] for r in rows[:5]], [False, True, False, False, "parent"])
        # In the ssh pane it is the other way around.
        panes, remotes = self.mixed("ssh")
        rows = vtabs.build(panes, panes[0], 40, 20, now=1000, remotes=remotes)
        self.assertEqual([r[2] for r in rows[:5]], [False, "parent", "parent", False, True])
        # In the sidebar: the pane focus goes back to.
        panes, remotes = self.mixed("side")
        for last, want in ((1, True), (2, "parent")):
            view = [dict(p, pane_last="1" if i == last else "0") for i, p in enumerate(panes)]
            rows = vtabs.build(view, view[0], 40, 20, now=1000, remotes=remotes)
            self.assertEqual(rows[1][2], want)

    def test_ssh_without_tmux_shows_what_the_remote_shell_runs(self):
        def view(title):
            local = pane(pane_pid="10", pane_current_command="ssh", pane_title=title)
            r = vtabs.Remotes()
            r.hosts = {"10": ("box", ("--", "box"))}
            with patch.object(vtabs, "load_remote", return_value=([], [])), patch.object(vtabs, "tmux"):
                return local, r.view([local], 1000)

        seen = set()
        for title, want in (("btop @ box", "1 ⇄ box · btop"), ("~ @ box", "1 ⇄ box · ~"),
                            ("[mosh] btop -p 1 @ box", "1 ⇄ box · btop -p 1"),
                            ("@ box", "1 ⇄ box"), ("me@box: ~", "1 ⇄ box")):
            local, remotes = view(title)
            self.assertEqual(text(vtabs.build([local], local, 40, 20, remotes=remotes))[1].strip("▌ "), want, title)
            seen.add(vtabs.shown_signature([dict(local, pane_title="x")], remotes, [], {}, 1000))
        self.assertEqual(len(seen), 4)  # a new activity repaints
        # A tmux session there is named instead.
        info = {"host": "box", "session": "work", "activity": None}
        self.assertEqual(vtabs.host_label(info), "⇄ box · work")

    @unittest.skipUnless(shutil.which("fish"), "needs fish")
    def test_fish_title_over_ssh_names_the_running_command(self):
        script = ROOT / "home/.config/fish/functions/fish_title.fish"
        def title(*argv):
            env = dict(os.environ, SSH_TTY="/dev/pts/1")
            out = subprocess.run(["fish", "-N", "-c", f"source '{script}'; cd /etc; fish_title $argv", *argv],
                                 env=env, capture_output=True, text=True, timeout=20)
            return out.stdout.strip().rpartition(" @ ")[0]

        self.assertEqual(title("btop"), "btop")
        self.assertEqual(title(), "etc")

    def test_moving_between_the_panes_of_a_mixed_window_repaints_it(self):
        def sig(focus):
            panes, remotes = self.mixed(focus)
            return vtabs.own_signature(panes, panes[0], remotes, 40, 20, True, False)

        self.assertNotEqual(sig("agent"), sig("ssh"))
        self.assertEqual(sig("agent"), sig("agent"))

    def test_local_agent_beside_ssh_without_a_live_remote(self):
        for change, status in (({"panes": None}, "box: …"), ({"lost": True}, "box: disconnected")):
            panes, remotes = self.mixed("agent")
            remotes[key(panes[0])].update(change)
            rows = vtabs.build(panes, panes[0], 40, 20, now=1000, remotes=remotes)
            self.assertIn(status, text(rows)[2])  # names the host itself: no second line
            self.assertFalse(any("⇄" in line for line in text(rows)))
            self.assertEqual([r[2] for r in rows[1:3]], [True, False])

    def test_shell_windows_show_a_prompt_and_where(self):
        home = os.path.expanduser("~")
        for path, want in ((home, "~"), (f"{home}/annex", "~/annex"), (f"{home}/a/attention", "attention/"),
                           ("/etc", "/etc"), ("/", "/"), ("/var/log/", "log/")):
            p = pane(pane_current_command="fish", pane_current_path=path, pane_title="git pull")
            self.assertEqual(vtabs.pane_label(p), want)
        for path, want in (("/home/u", "~"), ("/root", "~"), ("/home/u/annex", "~/annex"), ("/home", "/home")):
            p = remote_pane(pane_current_command="bash", pane_current_path=path)
            self.assertEqual(vtabs.pane_label(p), want)
        shell = pane(pane_current_command="fish", pane_current_path=f"{home}/annex")
        self.assertIn("1 $ ~/annex", text(vtabs.build([shell], shell, 40, 20))[1])
        # A disconnected ssh window is at a shell too, but named by its host.
        remotes = {key(shell): {"host": "box", "session": "work", "panes": None, "lost": True}}
        self.assertIn("1 ⇄ box · work", text(vtabs.build([shell], shell, 40, 20, remotes=remotes))[1])

    def test_recent_strip_lists_both_sides_of_a_mixed_window(self):
        panes, remotes = self.mixed("agent")
        me = pane(window_id="@8", window_index="8", pane_id="%8", sidebar=True)
        shell = pane(window_id="@8", window_index="8", pane_id="%7")
        lines = text(vtabs.build([*panes, me, shell], me, 40, 30, now=1000, remotes=remotes))
        strip = lines[next(i for i, line in enumerate(lines) if line.startswith(" recent")):]
        self.assertIn("One", strip[1])
        self.assertIn("Local task", strip[2])

    def test_paint_resets_scroll_region_before_homing(self):
        # A stale scroll region shorter than the pane scrolled every frame's
        # tree into history, leaving only the footer (2026-12-19).
        frame = vtabs.paint([([("x", "")], None, False)] * 3, 10, False)
        self.assertTrue(frame.startswith("\x1b[r\x1b[H"))

    def test_click_marks_remote_window_current_at_once(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        rows = [
            remote_pane(session_name="work", window_id="@5", window_active="1"),
            remote_pane(session_name="work", window_id="@6", window_active="0", pane_id="%9"),
            remote_pane(session_name="other", window_id="@6", window_active="1", pane_id="%8"),
        ]
        conn = ("--", "box")
        with patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}), \
                patch.object(vtabs.subprocess, "Popen") as popen:
            cache = vtabs.cache_dir()
            cache.mkdir(parents=True)
            path = cache / f"remote-{vtabs.conn_key('box', conn)}.tsv"
            path.write_text("".join(vtabs.SEP.join(r.get(f, "") for f in vtabs.FIELDS) + "\n" for r in rows))
            vtabs.remote_select("remote|box|work|@6|$0:@1", conn)
            got = vtabs.load_remote("box", time.time(), vtabs.conn_key("box", conn))
        self.assertEqual([(p["session_name"], p["window_id"], p["window_active"]) for p in got],
                         [("work", "@5", "0"), ("work", "@6", "1"), ("other", "@6", "1")])
        self.assertIn("select-window -t work:@6", popen.call_args.args[0][-1])

    def test_rediscovers_hosts_when_an_ssh_pane_changes_title(self):
        calls = []
        fake = lambda panes: calls.append(1) or {"10": (f"host{len(calls)}", ())}  # noqa: E731
        with unittest.mock.patch.object(vtabs, "ssh_children", fake):
            r = vtabs.Remotes()
            a = [pane(pane_pid="10", pane_current_command="ssh", pane_title="[s:1] on a")]
            r.discover(a)
            r.discover(a)  # unchanged: no ps
            self.assertEqual((len(calls), r.hosts["10"][0]), (1, "host1"))
            # Same shell pid, `exit` then `ssh b`: the title changes.
            r.discover([dict(a[0], pane_title="[t:1] on b")])
            self.assertEqual((len(calls), r.hosts["10"][0]), (2, "host2"))
            r.found_at -= vtabs.REDISCOVER + 1  # and re-checked periodically
            r.discover([dict(a[0], pane_title="[t:1] on b")])
            self.assertEqual(len(calls), 3)

    def test_poll_survives_a_lost_temp_file(self):
        # Another sidebar's poll of the same host moved or removed our file.
        done = unittest.mock.Mock(**{"poll.return_value": 0, "returncode": 0})
        r = vtabs.Remotes()
        r.running = {"h-1": (done, Path("/nonexistent/remote-h-1.1.part"))}
        r.last = {"h-1": time.monotonic()}
        with unittest.mock.patch.dict(os.environ, {"XDG_CACHE_HOME": tempfile.mkdtemp()}):
            r.poll()  # must not raise
        self.assertEqual(r.running, {})

    def test_widget_state_lists_a_shared_remote_window_once(self):
        rp = [remote_pane(session_name="w", window_id="@5", pane_title="✳ T", state="working")]
        one = pane(window_id="@1", pane_id="%1")
        two = pane(window_id="@2", pane_id="%2", window_index="2", pane_active="0")
        info = {"host": "box", "conn": ("--", "box"), "session": "w", "panes": rp}
        with unittest.mock.patch.object(vtabs, "option", lambda name: ""):  # no tmux in CI
            state = vtabs.widget_state([one, two], one, {key(one): info, key(two): info}, 0)
        self.assertEqual(sum(1 for w in state["windows"] if w["host"]), 1)

    def test_widget_claude_only_for_live_sessions(self):
        live = pane(pane_id="%1", state="working", **{"@cc-model": "Opus", "@cc-ctx": "5"})
        ended = pane(window_id="@2", pane_id="%2", window_index="2", pane_active="0",
                     **{"@cc-model": "Opus"})  # fmt: skip
        with unittest.mock.patch.object(vtabs, "option", lambda name: ""):
            state = vtabs.widget_state([live, ended], live, {}, 0)
        self.assertEqual([bool(w["claude"]) for w in state["windows"]], [True, False])

    def test_remote_target_survives_a_pipe_in_the_session_name(self):
        t = vtabs.remote_target("box", remote_pane(session_name="a|b", window_id="@5"), "$0:@1")
        self.assertEqual(vtabs.parse_remote_target(t), ("box", "a|b", "@5", "$0:@1"))

    def test_widget_read_does_not_wait_for_background_children(self):
        w = vtabs.Widget()
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with unittest.mock.patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}), \
                unittest.mock.patch.object(vtabs, "option", lambda name: ""), \
                unittest.mock.patch.object(w, "command", lambda: "echo hi; sleep 30 &"):
            w.maybe_run({}, "sig")
            w.proc.wait(timeout=5)  # sh exits; its sleep keeps stdout open
            start = time.monotonic()
            w.maybe_run({}, "sig")  # publish: must not block on the pipe
            self.assertLess(time.monotonic() - start, 1)
            self.assertEqual([t for t, _ in w.lines(20)[0]], [" hi"])

    def test_widget_result_collected_late_does_not_overwrite_newer(self):
        w = vtabs.Widget()
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with unittest.mock.patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}), \
                unittest.mock.patch.object(vtabs, "option", lambda name: ""), \
                unittest.mock.patch.object(w, "command", lambda: "echo old"):
            w.maybe_run({}, "sig")
            w.proc.wait(timeout=5)
            w.path().write_text("newer\n")  # another sidebar published meanwhile
            os.utime(w.path(), (w.started_at + 5, w.started_at + 5))
            w.maybe_run({}, "sig")  # collect: stale, dropped
            self.assertEqual(w.path().read_text(), "newer\n")
            # A run started later wins even if an older one published after it started.
            w.sig = None
            w.maybe_run({}, "sig2")
            w.proc.wait(timeout=5)
            os.utime(w.path(), (w.started_at - 1, w.started_at - 1))  # older run, finished later
            w.maybe_run({}, "sig2")
            self.assertEqual(w.path().read_text(), "old\n")
            self.assertEqual(w.path().stat().st_mtime, w.started_at)

    def test_first_kept_tree_wins(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with unittest.mock.patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}):
            cache = vtabs.cache_dir()
            cache.mkdir(parents=True)
            (cache / "remote-k.tsv").write_text("first")
            vtabs.snapshot_tree("k", "%1", 1000)
            (cache / "remote-k.tsv").write_text("later")
            vtabs.snapshot_tree("k", "%1", 1000)
            self.assertEqual(vtabs.lost_path("%1", 1000).read_text(), "first")
            self.assertEqual([f.name for f in cache.glob("*.part")], [])

    def test_widget_output_is_per_server(self):
        w = vtabs.Widget()
        with unittest.mock.patch.object(vtabs, "SOCKET", "/tmp/a"):
            a = w.path()
        with unittest.mock.patch.object(vtabs, "SOCKET", "/tmp/b"):
            self.assertNotEqual(a, w.path())

    def test_rows_point_back_at_their_own_local_window(self):
        rp = [remote_pane(session_name="w2", window_id="@5", pane_title="✳ T")]
        one = pane(window_id="@1", pane_id="%1", pane_title="[w1:1] x")
        two = pane(window_id="@2", pane_id="%2", window_index="2", pane_active="0", pane_title="[w2:1] y")
        remotes = {key(one): {"host": "box", "session": "w1", "panes": rp},
                   key(two): {"host": "box", "session": "w2", "panes": rp}}  # fmt: skip
        targets = [t for _, t, _ in vtabs.build([one, two], one, 40, 20, remotes=remotes) if t]
        self.assertIn(f"remote|box|w2|@5|{key(two)}", targets)

    def test_spinner_inference_is_remote_only(self):
        self.assertEqual(vtabs.state_of(pane(pane_title="⠂ x")), "")
        self.assertEqual(vtabs.state_of(remote_pane(pane_title="⠂ x")), "working")
        self.assertEqual(vtabs.state_of(remote_pane(pane_title="✳ x")), "")


def key(p):
    return vtabs.key(p)


class MoshAndSessionTests(unittest.TestCase):
    def test_mosh_client_reaches_the_host_as_mosh_did(self):
        # The mosh wrapper execs: mosh-client "-# ARGS |" IP PORT (ps splits it).
        for cmd, want in [
            ("/opt/homebrew/bin/mosh-client -# erb-main3 | 10.0.0.3 60001",
             ("erb-main3", ("--", "erb-main3"))),
            ("mosh-client -# --predict=always me@box | 10.0.0.1 60002",
             ("box", ("--", "me@box"))),
            ("mosh-client -# -p 60010 --ssh=ssh -p 2222 -i key box -- tmux a | 1.2.3.4 60010",
             ("box", ("-p", "2222", "-i", "key", "--", "box"))),
            ("mosh-client -# --ssh ssh box | 1.2.3.4 60010", ("box", ("--", "box"))),
            # mosh's own options after the split --ssh value stay mosh's.
            ("mosh-client -# --ssh=ssh -i key -p 60010 box | 1.2.3.4 60010",
             ("box", ("-i", "key", "--", "box"))),
            ("mosh-client -# --ssh=ssh -p 2222 --predict=always box | 1.2.3.4 60010",
             ("box", ("-p", "2222", "--", "box"))),
            ("mosh-client -# --ssh=ssh -i key -p 60000:60010 box | 1.2.3.4 60010",
             ("box", ("-i", "key", "--", "box"))),
            ("mosh-client -# --ssh=ssh -i key -p 61001 box | 1.2.3.4 61001",
             ("box", ("-i", "key", "--", "box"))),
            # ...but an ssh port that is not the one mosh uses stays ssh's.
            ("mosh-client -# --ssh=ssh -p 61001 box | 1.2.3.4 60001",
             ("box", ("-p", "61001", "--", "box"))),
            ("mosh-client -# --ssh=ssh -p 60005 -p 60000:60010 box | 1.2.3.4 60003",
             ("box", ("-p", "60005", "--", "box"))),
            # mosh -o (--predict-overwrite), clustered ssh flags, --local.
            ("mosh-client -# --ssh=ssh -o box | 1.2.3.4 60001",
             ("box", ("--", "box"))),
            ("mosh-client -# --ssh=ssh -o StrictHostKeyChecking=no box | 1.2.3.4 60001",
             ("box", ("-o", "StrictHostKeyChecking=no", "--", "box"))),
            ("mosh-client -# --ssh=ssh -Atp 2222 box | 1.2.3.4 60001",
             ("box", ("-A", "-p", "2222", "--", "box"))),
            ("mosh-client -# --ssh=ssh -p 50000 box | 1.2.3.4 50000",
             ("box", ("--", "box"))),
            ("mosh-client -# --local box | 127.0.0.1 60001", None),
            ("mosh-client -# -- box | 1.2.3.4 60010", ("box", ("--", "box"))),
            ("mosh-client 1.2.3.4 60010", None),  # run by hand: no destination
            # A quoted --ssh value cannot be split back: unknown, not the jump host.
            ("""mosh-client -# --ssh=ssh -o ProxyCommand="ssh -W %h:%p bastion" box | 1.2.3.4 60010""",
             None),
            ("mosh-client -# --predict=always | 1.2.3.4 60010", None),
        ]:  # fmt: skip
            self.assertEqual(vtabs.conn_target(cmd.split()), want, cmd)
        # The same host over ssh and mosh shares one cache.
        self.assertEqual(
            vtabs.conn_key(*vtabs.conn_target("ssh erb-main3".split())),
            vtabs.conn_key(*vtabs.conn_target("mosh-client -# erb-main3 | 1.2.3.4 60001".split())),
        )
        self.assertIsNone(vtabs.conn_target("vim ssh".split()))

    def test_session_from_title_forms(self):
        for title, session in [
            ("[main] ✳ Local-style title (~/Programming)", "main"),  # set-titles-string here
            ("[mosh] [work:2] ✳ x (~)", "work"),
            ("[mosh] claude:notes @ erb-main3", None),  # names no session
            ("plan @ erb-main3", None),
        ]:
            self.assertEqual(vtabs.remote_session(title), session, title)
        self.assertEqual(vtabs.title_window("[mosh] claude:notes @ erb-main3"), "claude:notes")
        self.assertEqual(vtabs.title_window("a @ b @ host"), "a @ b")
        self.assertIsNone(vtabs.title_window("✳ no host"))

    def remote(self):
        """A host with two attached sessions (the erb-main3 case)."""
        rp = [
            remote_pane(session_name="work", window_id="@13", window_name="plan"),
            remote_pane(session_name="ops", window_id="@8", window_name="claude:notes",
                        pane_id="%2"),
            remote_pane(session_name="erb", window_id="@10", window_name="claude:notes",
                        session_attached="0", pane_id="%3"),
        ]  # fmt: skip
        clients = [
            {"session": "ops", "size": "229x81", "activity": 200},
            {"session": "work", "size": "229x81", "activity": 100},
        ]
        return rp, clients

    def test_session_picked_by_shown_window_name(self):
        rp, clients = self.remote()
        pick = vtabs.pick_session
        self.assertEqual(pick("plan @ erb-main3", rp, clients, "229x81"), "work")
        self.assertEqual(pick("[mosh] claude:notes @ erb-main3", rp, clients, "229x81"), "ops")
        # An explicit session in the title wins.
        self.assertEqual(pick("[erb] x (~)", rp, clients, "229x81"), "erb")

    def test_session_picked_by_client_size_then_kept(self):
        rp, clients = self.remote()
        clients[1]["size"] = "100x40"
        pick = vtabs.pick_session
        # The title names no window there: the client at this pane's size.
        self.assertEqual(pick("~ @ erb-main3", rp, clients, "100x40"), "work")
        # Indistinguishable: keep what was resolved before, never flip...
        clients[1]["size"] = "229x81"
        self.assertEqual(pick("~ @ erb-main3", rp, clients, "229x81", previous="work"), "work")
        # ...else the most recently active client's session.
        self.assertEqual(pick("~ @ erb-main3", rp, clients, "229x81"), "ops")
        # Several clients on one session: any of them can match, and the
        # latest of them ranks the session.
        many = [
            {"session": "work", "size": "80x24", "activity": 100},
            {"session": "ops", "size": "229x81", "activity": 200},
            {"session": "work", "size": "229x81", "activity": 300},
        ]
        self.assertEqual(pick("~ @ erb-main3", rp, many, "229x81"), "work")
        self.assertEqual(pick("~ @ erb-main3", rp, many[:2], "80x24"), "work")
        # A plain shell over ssh on that host: no hint points anywhere.
        self.assertIsNone(pick("user@box: ~", rp, clients, "120x30"))
        # ...also after it showed a session (detached there): no stale answer.
        self.assertIsNone(pick("user@box: ~", rp, clients, "120x30", previous="work"))
        self.assertEqual(pick("user@box: ~", rp, clients[:1], "120x30"), "ops")  # only one attached
        # A bracketed window name is no session there: "[wip] x @ host".
        self.assertEqual(pick("[wip] x @ erb-main3", rp, clients, "229x81", previous="work"), "work")
        # A wrong hint (no such window) narrows nothing.
        self.assertEqual(pick("gone @ erb-main3", rp, clients, "229x81", previous="work"), "work")
        # No client rows (an older cache): sessions tmux marks attached.
        # (Two attached, nothing matches: no guess; the shown window still works.)
        self.assertIsNone(pick("~ @ h", rp, [], "1x1"))
        self.assertEqual(pick("plan @ h", rp, [], "1x1"), "work")
        self.assertIsNone(pick("~ @ h", None, [], "1x1"))

    def test_status_probe_ignores_screen_content(self):
        match = vtabs.match_status_line
        # Status bar off (or at the bottom) and ordinary output on the top line.
        lines = ["1 file changed, 3 insertions(+)", "", "❯ "]
        self.assertEqual(match(lines, {"0", "1"}), "1")  # without the window: fooled
        self.assertIsNone(match(lines, {"0", "1"}, window="zsh"))
        # A real status bar names the shown window.
        self.assertEqual(match(["❯ ", "[0] 0:zsh* 1:vim"], {"0", "1"}, window="zsh"), "0")
        self.assertEqual(
            match(["❯ ", " bob-operator   1  claude:erbot +   erb-main3"],
                  {"bob-operator", "fleet-scout"}, window="claude:erbot"),
            "bob-operator",
        )  # fmt: skip

    def test_bracketed_window_name_is_not_a_session_that_exists(self):
        rp = [
            remote_pane(session_name="ops", window_id="@1", window_name="[wip] notes", pane_id="%1"),
            remote_pane(session_name="wip", window_id="@2", window_name="zsh", pane_id="%2",
                        session_attached="0"),
        ]  # fmt: skip
        clients = [{"session": "ops", "size": "100x40", "activity": 1}]
        title = "[wip] notes @ box"
        self.assertEqual(vtabs.pick_session(title, rp, clients, "100x40"), "ops")
        self.assertEqual(vtabs.pick_session(title, rp, clients, "100x40", strict=True), "ops")
        # A real [sess] title (no such window) still names the session.
        self.assertEqual(vtabs.pick_session("[wip] ✳ x (~)", rp, clients, "100x40"), "wip")
        # Before the first poll: the bracket in a "win @ host" title is not trusted.
        self.assertIsNone(vtabs.pick_session(title, None, [], "100x40"))
        self.assertIsNone(vtabs.pick_session(title, None, [], "100x40", strict=True))
        self.assertEqual(vtabs.pick_session("[wip] ✳ x (~)", None, [], "100x40"), "wip")

    def test_bracketed_app_title_is_not_trusted_before_a_poll(self):
        # vim's default title is "[No Name] - VIM": no poll to check it against.
        for title in ("[No Name] - VIM", "[mosh] [No Name] - VIM", "[+] notes.md - VIM"):
            self.assertIsNone(vtabs.pick_session(title, None, [], "1x1"), title)
            self.assertEqual(
                vtabs.pick_session(title, None, [], "1x1", previous="work"), "work", title
            )
        # A tag saved from such a title before this check existed is not kept.
        self.assertIsNone(vtabs.pick_session("[No Name] - VIM", None, [], "1x1", previous="No Name"))
        self.assertEqual(
            vtabs.pick_session("[No Name] - VIM", None, [], "1x1", previous="No Name", argv_session="w"),
            "w",
        )
        # Whole remote-tmux titles are still trusted before a poll.
        for title, sess in (
            ("[work] vim (/srv/app)", "work"),
            ("[mosh] [work:2] zsh", "work"),
            ("[ops:1]", "ops"),
            ('dev:1:claude - "x"', "dev"),
        ):
            self.assertEqual(vtabs.pick_session(title, None, [], "1x1"), sess, title)

    def test_bare_mosh_title_names_no_session(self):
        # mosh-client titles "[mosh] " while the remote sets no title.
        for title in ("[mosh] ", "[mosh]", " [mosh] "):
            self.assertIsNone(vtabs.remote_session(title), title)
            self.assertIsNone(vtabs.pick_session(title, None, [], "1x1"), title)
        self.assertEqual(vtabs.remote_session("[mosh] [work:1] x (~)"), "work")

    def test_poll_output_round_trips_panes_and_clients(self):
        rp, _ = self.remote()
        line = vtabs.SEP.join(rp[0].get(f, "") for f in vtabs.FIELDS)
        text = f"{line}\nclient{vtabs.SEP}work{vtabs.SEP}229{vtabs.SEP}81{vtabs.SEP}1700\n"
        panes, clients = vtabs.parse_remote(text, "box")
        self.assertEqual([p["session_name"] for p in panes], ["work"])
        self.assertEqual(panes[0]["window_name"], "plan")
        self.assertEqual(clients, [{"session": "work", "size": "229x81", "activity": 1700}])
        # Caches from before @agent-ask, before @agent-refs and before
        # window_name (e.g. a kept disconnected tree): read by their own
        # layouts, missing fields empty.
        old = vtabs.SEP.join(rp[0].get(f, "") for f in vtabs.OLD_LAYOUTS[0])
        panes, _ = vtabs.parse_remote(old + "\n", "box")
        self.assertEqual((panes[0]["window_name"], panes[0]["@agent-ask"]), ("plan", ""))
        for fields, name in zip(vtabs.OLD_LAYOUTS[1:], ("plan", "")):
            old = vtabs.SEP.join(rp[0].get(f, "") for f in fields)
            panes, _ = vtabs.parse_remote(old + "\n", "box")
            got = (panes[0]["session_name"], panes[0]["window_name"], panes[0]["@agent-refs"])
            self.assertEqual(got, ("work", name, ""))
        cmd = vtabs.poll_command()
        self.assertIn("tmux list-panes -a -F", cmd)
        self.assertIn("tmux list-clients -F", cmd)
        args = shlex.split(cmd)
        self.assertEqual(args[10:13], ["&&", "sh", "-c"])
        self.assertEqual(len(args), 14)  # each format and the scan are single arguments
        self.assertNotIn("args=", args[-1])

    def test_view_names_the_session_and_tags_it_for_after_disconnect(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}).start()
        self.addCleanup(patch.stopall)
        rp, clients = self.remote()
        cache = vtabs.cache_dir()
        cache.mkdir(parents=True)
        conn = ("--", "erb-main3")
        ckey = vtabs.conn_key("erb-main3", conn)
        lines = [vtabs.SEP.join(p.get(f, "") for f in vtabs.FIELDS) for p in rp]
        lines += [vtabs.SEP.join(["client", c["session"], *c["size"].split("x"), str(c["activity"])])
                  for c in clients]  # fmt: skip
        (cache / f"remote-{ckey}.tsv").write_text("\n".join(lines) + "\n")
        local = pane(pane_pid="10", pane_current_command="mosh-client", pane_width="229",
                     pane_height="81", pane_title="[mosh] plan @ erb-main3")
        r = vtabs.Remotes()
        r.hosts = {"10": ("erb-main3", conn)}
        calls = []
        with patch.object(vtabs, "tmux", lambda *a: calls.append(a)):
            view = r.view([local], time.time())
        self.assertEqual(view[key(local)]["session"], "work")
        self.assertIn(f"erb-main3|{ckey}|work", calls[0])
        rows = vtabs.build([local], local, 40, 20, remotes=view)
        self.assertIn("⇄ erb-main3 · work", text(rows)[1])

    def test_disconnected_session_stays_listed_live(self):
        lost = remote_pane(session_name="beta", window_id="@1", pane_id="%1", pane_pid="100")
        live = remote_pane(session_name="beta", window_id="@1", pane_id="%1", pane_pid="100",
                           state="blocked", since="900")  # fmt: skip
        alpha = remote_pane(session_name="alpha", window_id="@2", pane_id="%2", pane_pid="101")
        remotes = {
            "$0:@1": {"host": "box", "session": "beta", "lost": True, "panes": [lost], "conn": None},
            "$0:@2": {"host": "box", "session": "alpha", "panes": [live, alpha],
                      "conn": ("--", "box")},
        }  # fmt: skip
        # The dim tree shows no state: a blocked agent there must show here.
        self.assertEqual(vtabs.remote_elsewhere(remotes), {"box": {"beta": (1, "blocked")}})

    def test_set_if_values_are_literal_in_tmux(self):
        if not shutil.which("tmux"):
            self.skipTest("tmux not installed")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        sock, pwned = os.path.join(tmp, "s"), os.path.join(tmp, "pwned")
        env = {k: v for k, v in os.environ.items() if k != "TMUX"}
        run = lambda *a: subprocess.run(["tmux", "-S", sock, *a], env=env,  # noqa: E731
                                        capture_output=True, text=True, timeout=10).stdout.strip()
        run("-f", "/dev/null", "new-session", "-d", "-s", "t", "sleep 60")
        self.addCleanup(run, "kill-server")
        p = run("display", "-p", "#{pane_id}")
        # A session name from a remote-set title: spaces, commas, braces, #(...).
        old = f"box|k|my proj, #(touch {pwned}) {{x}}"
        run("set-option", "-p", "-t", p, "@vtabs-ssh", old)
        new = f"{old} #{{pane_id}} 2"
        run(*vtabs.set_if(p, "@vtabs-ssh", old, new))
        self.assertEqual(run("show", "-pv", "-t", p, "@vtabs-ssh"), new)
        run(*vtabs.set_if(p, "@vtabs-ssh", old, "other"))  # no longer old: unchanged
        self.assertEqual(run("show", "-pv", "-t", p, "@vtabs-ssh"), new)
        self.assertFalse(os.path.exists(pwned))
        self.assertEqual(vtabs.remote_session("[work:1]"), "work")  # empty inner title

    def test_temp_files_of_dead_sidebars_are_swept(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}).start()
        self.addCleanup(patch.stopall)
        cache = vtabs.cache_dir()
        cache.mkdir(parents=True)
        old, new = cache / "remote-h-1.123.part", cache / "remote-h-1.456.part"
        old.write_text("x")
        new.write_text("y")
        os.utime(old, (0, 0))
        vtabs.Remotes()
        self.assertEqual((old.exists(), new.exists()), (False, True))


class SwitchStabilityTests(unittest.TestCase):
    """What a hidden sidebar draws is what tmux shows on a switch."""

    def test_own_finished_turn_is_drawn_seen_while_hidden(self):
        a = pane(window_id="@1", window_index="1", pane_id="%1", state="done", since="900")
        b = pane(window_id="@2", window_index="2", pane_id="%2", state="done", since="900",
                 window_active="0")
        side_b = pane(window_id="@2", window_index="2", pane_id="%3", sidebar=True,
                      window_active="0", pane_active="0")  # fmt: skip
        rows = vtabs.build([a, b, side_b], side_b, 40, 20, now=1000, hidden=True)
        glyph = lambda r: r[0][-1]  # noqa: E731
        self.assertEqual(glyph(rows[1]), ("+", "1;38;5;123"))  # window 1: unseen
        self.assertEqual(glyph(rows[2]), ("+", "1;38;5;242"))  # own window: seen
        # Shown (e.g. in an unfocused terminal): the real, unseen state.
        rows = vtabs.build([a, b, side_b], side_b, 40, 20, now=1000)
        self.assertEqual(glyph(rows[2]), ("+", "1;38;5;123"))

    def test_signature_ignores_noise_and_catches_what_is_shown(self):
        a = pane(pane_title="✳ Task", pane_current_command="claude", history_size="10", cursor_y="3")
        sig = lambda *p, now=1000: vtabs.shown_signature(list(p), {}, [], {}, now)  # noqa: E731
        base = sig(a)
        # Output scrolling past and a spinner frame are not something shown.
        self.assertEqual(base, sig(dict(a, history_size="99", cursor_y="7", pane_title="⠂ Task")))
        self.assertNotEqual(base, sig(dict(a, pane_title="✳ Other task")))
        self.assertNotEqual(base, sig(dict(a, **{"@agent-state": "done", "@agent-state-since": "990"})))
        b = dict(a, **{"@agent-state": "done", "@agent-state-since": "990"})
        self.assertEqual(sig(b, now=1000), sig(b, now=1010))
        self.assertNotEqual(sig(b, now=1000), sig(b, now=1100))  # "now" -> "1m"

    def test_hidden_sidebar_reads_the_published_view(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}).start()
        self.addCleanup(patch.stopall)
        patch.object(vtabs, "SOCKET", "/tmp/test-shared").start()
        me = pane(window_id="@1", pane_id="%9", sidebar=True)
        other = pane(window_id="@2", pane_id="%8", sidebar=True)
        bar = types.SimpleNamespace(
            panes=[me, other], me=me, widget=[], procs={},
            remotes={"$0:@1": {"host": "h", "conn": ("--", "h"), "session": "s", "panes": [],
                               "failed": False}},
        )  # fmt: skip
        woken = []
        shared = vtabs.Shared()
        with patch.object(vtabs, "tmux", lambda *a: woken.append(a)):
            shared.publish(bar, time.time())
            self.assertEqual(woken, [])  # first sight: nothing to compare with
            bar.panes = [me, other, pane(window_id="@3", pane_title="✳ New")]
            shared.publish(bar, time.time())
        self.assertEqual(woken, [("wait-for", "-S", "vtabs-@2")])  # not itself
        got = vtabs.Shared.read(time.time())
        self.assertEqual(got["$0:@1"]["conn"], ("--", "h"))
        self.assertIsNone(vtabs.Shared.read(time.time() + 60))  # nobody keeps it current


class WrappedAgentTests(unittest.TestCase):
    """An agent started by a wrapper (`tmux new-window "zsh -il script"`) stays in
    the shell's process group, so tmux reports the shell as the pane's command."""

    PS = "\n".join([
        "100 1 Ss+ ttys001 fish",                       # %1's shell, the group leader
        "101 100 S+ ttys001 zsh -il /tmp/queued-agy.sh",
        "102 101 R+ ttys001 agy --model gemini",         # the agent, foreground
        "103 102 R+ ttys001 /usr/bin/python3 helper.py",
        "200 1 Ss ttys002 fish",                         # %2: agent in the background only
        "201 200 S ttys002 claude",
        "300 1 Ss+ ttys003 zsh",                         # %3: an ordinary shell...
        "301 300 S ttys003 script -q /dev/null claude",  # ...whose background `script`
        "302 301 S+ ttys009 claude -p x",                #    runs claude on its own pty
        "400 1 Ss+ ttys004 claude",                      # %4: the pane process itself
    ])

    def test_scan_finds_foreground_agents_under_the_shell(self):
        panes = {"100": "%1", "200": "%2", "300": "%3", "400": "%4"}
        self.assertEqual(vtabs.pane_agents(self.PS, panes), {"%1": "agy", "%4": "claude"})

    def test_the_agent_closest_to_the_shell_wins(self):
        # agy runs `claude -p` (also foreground); after pid wraparound the child sorts first.
        ps = "\n".join([
            "100 1 Ss+ ttys001 fish",
            "5 102 R+ ttys001 claude -p review",
            "101 100 S+ ttys001 zsh -il /tmp/queued-agy.sh",
            "102 101 R+ ttys001 agy",
        ])
        self.assertEqual(vtabs.pane_agents(ps, {"100": "%1"}), {"%1": "agy"})

    def test_overlay_makes_the_pane_an_agent_everywhere(self):
        refs = {"@agent-refs": "o/app#12:a:999"}
        p = pane(pane_id="%1", pane_current_command="fish", pane_title="✦ Optimize TTFT",
                 state="working", since="990", **refs)
        shell = pane(pane_id="%3", pane_current_command="zsh", pane_title="old title")
        panes = [p, shell]
        vtabs.apply_agents(panes, {"%1": "agy", "%3": "vim"})  # not a harness: ignored
        self.assertEqual((p["pane_current_command"], p["pane_shell_command"]), ("agy", "fish"))
        self.assertEqual(shell["pane_current_command"], "zsh")
        self.assertEqual(vtabs.pane_label(p), "Optimize TTFT")  # the title, not the directory
        self.assertEqual(vtabs.harness(p), "agy")
        self.assertEqual(vtabs.shown_ref(p), "app#12")
        self.assertEqual([m[3] for m in vtabs.find_matches(("o", "app", "12"), panes, {})], ["$0:@1"])
        # Not dropped as a stale state left at a shell.
        with patch.object(vtabs, "tmux") as tmux:
            vtabs.clear_stale([p], 2000, {"%1": 1000}, {}, 1999)
        self.assertFalse(tmux.called)

    def test_hub_scanner_publishes_agents(self):
        # The hub's scanner (what live sidebars run), not only `vtabs.py procs`.
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        outputs = {"ps": "", "agents": self.PS, "lsof": ""}

        class FakePopen:
            def __init__(self, argv, **kw):
                self.out = outputs["agents" if argv == vtabs.AGENTS_PS else argv[0]]

            def communicate(self, timeout=None):
                return self.out, ""

        with patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}), patch.object(vtabs.subprocess, "Popen", FakePopen):
            scanner = vtabs.HubProcs(-1)  # wake fd -1: the wake write fails quietly
            scanner._scan({"100": "%1", "300": "%3"})
            self.assertEqual(vtabs.foreground_agents(), {"%1": "agy"})
            # A failed ps (no output) keeps the previous agents, not "none".
            outputs["agents"] = ""
            scanner._scan({"100": "%1", "300": "%3"})
            self.assertEqual(vtabs.foreground_agents(), {"%1": "agy"})

    def test_find_ignores_the_sidebars_cached_overlay(self):
        # The sidebars' cached scan still says agy, but it has exited: find asks
        # for a snapshot without that overlay and applies its own scan.
        left = pane(pane_id="%1", pane_pid="100", pane_current_command="fish", state="done",
                    **{"@agent-refs": "o/app#12:a:999"})

        def snapshot(overlay=True):
            panes = [dict(left)]
            if overlay:
                vtabs.apply_agents(panes, {"%1": "agy"})
            return panes

        ps = types.SimpleNamespace(stdout="100 1 Ss+ ttys001 fish\n")
        with patch.object(vtabs, "snapshot", side_effect=snapshot), \
                patch.object(vtabs.Shared, "read", return_value={}), \
                patch.object(vtabs.subprocess, "run", return_value=ps), \
                patch("sys.stdout"), self.assertRaises(SystemExit) as ctx:
            vtabs.find("o/app#12", "--list")
        self.assertEqual(ctx.exception.code, 1)  # no agent there now: not found

    def test_find_survives_a_failing_ps(self):
        agent = pane(pane_id="%2", pane_current_command="claude", state="done",
                     **{"@agent-refs": "o/app#12:a:999"})
        with patch.object(vtabs, "snapshot", return_value=[agent]), \
                patch.object(vtabs.Shared, "read", return_value={}), \
                patch.object(vtabs.subprocess, "run", side_effect=OSError("no ps")), \
                patch("sys.stdout") as out:
            vtabs.find("o/app#12", "--list")  # no SystemExit: found from tmux's view
        self.assertIn("main:1", "".join(c.args[0] for c in out.write.call_args_list))

    def test_snapshot_reads_only_a_recent_scan(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}):
            path = vtabs.Procs.agents_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"%1": "agy"}))
            self.assertEqual(vtabs.foreground_agents(), {"%1": "agy"})
            old = time.time() - vtabs.AGENTS_FRESH - 5
            os.utime(path, (old, old))
            self.assertEqual(vtabs.foreground_agents(), {})  # no visible sidebar scanning
            path.write_text("not json")
            self.assertEqual(vtabs.foreground_agents(), {})


class StaleStateTests(unittest.TestCase):
    def test_agent_state_dropped_once_pane_stays_at_a_shell(self):
        gone = pane(pane_id="%1", pane_current_command="fish", state="done", since="100", seen="100")
        suspended = pane(pane_id="%2", pane_current_command="fish", state="blocked", since="100")
        running = pane(pane_id="%3", pane_current_command="agy", state="working", since="100")
        side = pane(pane_id="%0", pane_current_command="fish", state="done", sidebar=True)
        panes = [gone, suspended, running, side]
        procs = {"%2": {"ports": [], "stopped": ["claude"]}}  # Ctrl-Z'd agent
        at_shell = {}

        def run(now, procs_at):
            with patch.object(vtabs, "tmux") as tmux:
                vtabs.clear_stale(panes, now, at_shell, procs, procs_at)
            if not tmux.called:
                return set()
            args = tmux.call_args.args
            return {args[i + 1] for i, a in enumerate(args) if a == "-t"}

        self.assertEqual(run(1000, 999), set())  # just seen at the shell
        self.assertEqual(run(1010, 1005), set())  # not long enough yet
        self.assertEqual(run(1020, 999), set())  # no process scan since then
        self.assertEqual(run(1020, 1012), {"%1"})  # gone; suspended one kept
        gone["@agent-seen"] = ""  # a finish nobody has seen yet stays until it is
        self.assertEqual(run(1021, 1012), set())
        gone["@agent-seen"] = "100"
        self.assertEqual(set(at_shell), {"%1", "%2"})
        gone["pane_current_command"] = "claude"  # an agent again: timer resets
        run(1030, 1025)
        self.assertNotIn("%1", at_shell)


class StallTests(unittest.TestCase):
    """A busy tmux server (a 5 s timeout) must not close sidebars."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"XDG_CACHE_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.log = Path(tmp.name, "tmux-vtabs", "sidebar-error.log")

    def test_update_waits_out_a_busy_server(self):
        bar = vtabs.Sidebar("%0")
        busy = subprocess.TimeoutExpired(["tmux"], 5)
        side = pane(pane_id="%0", sidebar=True)
        with patch.object(vtabs, "snapshot", side_effect=[busy, busy, [side]]):
            self.assertTrue(bar.update())
        self.assertEqual(bar.me, side)
        self.assertIn("TimeoutExpired", self.log.read_text())

    def test_hook_commands_never_fail_in_tmux(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        env = {**{k: v for k, v in os.environ.items() if k != "TMUX"}, "XDG_CACHE_HOME": tmp}
        # No such server: every tmux call fails. A hook's run-shell must still
        # see exit 0 (tmux would show the failure over the active pane).
        for command in ("tidy", "fit", "refresh", "ensure", "seen"):
            result = subprocess.run(
                [sys.executable, str(SCRIPT), os.path.join(tmp, "nope"), command],
                env=env, capture_output=True, text=True, timeout=30,
            )  # fmt: skip
            self.assertEqual(result.returncode, 0, (command, result.stderr))
        self.assertTrue((Path(tmp) / "tmux-vtabs" / "sidebar-error.log").exists())  # logged instead

    def test_update_rides_out_transient_failures(self):
        sock = tempfile.NamedTemporaryFile(delete=False)
        self.addCleanup(os.unlink, sock.name)
        bar = vtabs.Sidebar("%0")
        me = pane(pane_id="%0")
        results = iter([SystemExit("server busy"), OSError(35, "fork: Resource temporarily unavailable"),
                        [pane(pane_id="%1")], [me]])  # fmt: skip

        def snapshot():
            r = next(results)
            if isinstance(r, BaseException):
                raise r
            return r

        with patch.object(vtabs, "SOCKET", sock.name), patch.object(vtabs, "snapshot", snapshot), \
                patch.object(vtabs.time, "sleep"):
            self.assertTrue(bar.update())  # errors, then a listing without it once: still here
        self.assertFalse(self.log.with_name("sidebar-exits.log").exists())

    def test_update_exits_when_server_or_pane_is_gone(self):
        bar = vtabs.Sidebar("%0")
        with patch.object(vtabs, "snapshot", side_effect=SystemExit("no server running")):
            self.assertFalse(bar.update())
        with patch.object(vtabs, "snapshot", return_value=[pane(pane_id="%1")]):
            self.assertFalse(bar.update())
        exits = self.log.with_name("sidebar-exits.log").read_text().splitlines()
        self.assertEqual(len(exits), 2)
        self.assertIn("%0", exits[0])
        self.assertIn("list-panes failed: no server running", exits[0])
        self.assertIn("own pane not in list-panes (1 panes)", exits[1])

    def test_exit_log_is_bounded_and_one_line_per_exit(self):
        with patch.object(vtabs, "EXIT_LOG_KEEP", 3):
            for i in range(60):
                vtabs.note_exit("%0", f"crashed: Traceback\n  frame\nValueError: {i}")
        exits = self.log.with_name("sidebar-exits.log").read_text().splitlines()
        self.assertLess(len(exits), 30)  # trimmed now and then, not grown to 60
        self.assertTrue(exits[-1].endswith("frame | ValueError: 59"))

    def test_sidebars_exiting_together_lose_no_exit_lines(self):
        # e.g. toggle off: every sidebar's SIGHUP handler writes at once.
        code = "import sys, vtabs; vtabs.note_exit(f'%{sys.argv[1]}', 'signal SIGHUP')"
        env = {**os.environ, "XDG_CACHE_HOME": str(self.log.parent.parent),
               "PYTHONPATH": str(SCRIPT.parent)}  # fmt: skip
        procs = [subprocess.Popen([sys.executable, "-c", code, str(i)], env=env) for i in range(20)]
        for proc in procs:
            proc.wait(timeout=30)
        exits = self.log.with_name("sidebar-exits.log").read_text().splitlines()
        self.assertEqual(sorted(line.split()[2] for line in exits), sorted(f"%{i}" for i in range(20)))
        # ...also while trims run (tiny limit: most writers trim).
        self.log.with_name("sidebar-exits.log").unlink()
        code = ("import sys, vtabs; vtabs.EXIT_LOG_KEEP = 25; "
                "vtabs.note_exit(f'%{sys.argv[1]}', 'signal SIGHUP ' + 'x' * 1000)")  # fmt: skip
        procs = [subprocess.Popen([sys.executable, "-c", code, str(i)], env=env) for i in range(20)]
        for proc in procs:
            proc.wait(timeout=30)
        exits = self.log.with_name("sidebar-exits.log").read_text().splitlines()
        self.assertEqual(len(exits), 20)  # each trim keeps 25: none dropped

    def test_signal_exit_is_not_a_list_panes_failure(self):
        bar = vtabs.Sidebar("%0")
        with patch.object(vtabs, "snapshot", side_effect=SystemExit(129)):  # killed() mid-snapshot
            with self.assertRaises(SystemExit):
                bar.update()
        self.assertFalse(self.log.with_name("sidebar-exits.log").exists())

    def test_missing_sidebars(self):
        panes = [
            pane(pane_id="%0", window_id="@1", sidebar=True),
            pane(pane_id="%1", window_id="@1"),
            pane(pane_id="%2", window_id="@2"),  # its sidebar died
            pane(pane_id="%3", window_id="@3", sidebar=True),
            pane(pane_id="%4", window_id="@3"),
        ]
        self.assertEqual(vtabs.missing_sidebars(panes), ["@2"])

    def test_heal_once_per_interval_per_server_and_not_for_zoomed(self):
        side = pane(pane_id="%0", window_id="@1", sidebar=True)
        lost = pane(pane_id="%2", window_id="@2")  # its sidebar died
        zoom = pane(pane_id="%3", window_id="@3")  # zoomed: ensure() skips it

        def run(panes, now, zoomed="@1 0\n@2 0\n@3 1\n"):
            result = subprocess.CompletedProcess([], 0, zoomed, "")
            with patch.object(vtabs, "tmux", return_value=result), \
                    patch.object(vtabs.subprocess, "Popen") as spawn:
                vtabs.heal(panes, now)
            if spawn.called:
                self.assertEqual(spawn.call_args.args[0][-1], "ensure")
            return spawn.called

        self.assertFalse(run([side], 1000))  # nothing missing
        self.assertFalse(run([side, zoom], 1000))  # only a zoomed window
        self.assertFalse(run([side, lost], 1010))  # another sidebar checked just now
        self.assertTrue(run([side, lost], 2000))
        self.assertFalse(run([side, lost], 2030))  # once per HEAL_EVERY per server
        # Still missing after a try (e.g. too narrow to split): back off.
        self.assertFalse(run([side, lost], 2061))
        lost2 = pane(pane_id="%4", window_id="@4")
        self.assertTrue(run([side, lost, lost2], 2062))  # a new loss: try again
        self.assertFalse(run([side, lost, lost2], 2200))
        self.assertTrue(run([side, lost, lost2], 2663))
        # Healed, then lost again: a new loss, not a failed try.
        self.assertFalse(run([side], 2700))
        self.assertTrue(run([side, lost, lost2], 2724))
        # A busy server times out the check: nothing was tried, so no backoff.
        lost3 = pane(pane_id="%5", window_id="@5")
        busy = subprocess.TimeoutExpired(["tmux"], 5)
        with patch.object(vtabs, "tmux", side_effect=busy), self.assertRaises(subprocess.TimeoutExpired):
            vtabs.heal([side, lost3], 2800)
        self.assertTrue(run([side, lost3], 2861))


class ProcsTests(unittest.TestCase):
    PS = "\n".join([
        "  100     1 Ss   -fish",
        "  110   100 S+   /opt/homebrew/bin/node /app/node_modules/.bin/vite --port 5173",
        "  120   100 T    vim notes.md",
        "  121   120 T    vim notes.md",
        "  200     1 Ss   -fish",
        "  210   200 S+   claude",
        "  300     1 S    /usr/sbin/sshd",
    ])  # fmt: skip
    LSOF = "\n".join([
        "p110", "n127.0.0.1:5173", "n[::1]:5173",  # v4 and v6: one port
        "p210", "n127.0.0.1:50289",  # Claude Code's own OS-assigned port
        "p300", "n*:22",  # not under any pane
    ])  # fmt: skip

    def test_ports_and_stopped_jobs_by_pane(self):
        got = vtabs.pane_procs(self.PS, self.LSOF, {"100": "%1", "200": "%2"})
        self.assertEqual(got, {"%1": {"ports": [(5173, "vite")], "stopped": ["vim"]}})

    def test_names_under_interpreters(self):
        for args, want in [
            ("/opt/homebrew/bin/node /app/node_modules/.bin/vite --port 5173", "vite"),
            (".../Python.app/Contents/MacOS/Python -m http.server 8765", "http.server"),
            ("/venv/bin/python3 /venv/bin/uvicorn app:app", "uvicorn"),
            ("postgres -D /data", "postgres"),
            ("node", "node"),
        ]:  # fmt: skip
            self.assertEqual(vtabs.proc_name(args), want, args)

    def test_row_under_window_opens_its_process_tree(self):
        panes = [pane(pane_id="%0", sidebar=True), pane(pane_id="%1", pane_title="✳ Dev"),
                 pane(window_id="@2", window_index="2", pane_id="%2", window_active="0")]
        found = {"%1": {"ports": [[5173, "vite"], [5174, "vite"], [8000, "api"]], "stopped": ["vim"]}}
        rows = vtabs.build(panes, panes[0], 50, 20, procs=found)
        lines = text(rows)
        self.assertEqual(lines[2], "   ↳ :5173,5174 vite · :8000 api · stopped: vim")
        self.assertEqual(rows[2][1], "procs|%1|$0:@1")
        self.assertEqual(lines[3].strip()[:1], "2")  # nothing under a quiet window
        bar = vtabs.Sidebar("%0")
        bar.panes, bar.me, bar.procs = panes, panes[0], found
        with patch.object(vtabs, "tmux") as tmux, patch.object(vtabs, "process_popup") as popup:
            tmux.return_value.returncode = 0
            bar.keys(b"\x1b[<0;5;3M")  # click the row
            popup.assert_called_once_with("%1")
            popup.reset_mock()
            bar.keys(b"P")  # P on the selected window: its notable pane
            popup.assert_called_once_with("%1")

    def test_published_scan_is_read_until_stale(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}):
            scan = vtabs.Procs()
            self.assertEqual(scan.view(time.time()), {})
            path = vtabs.Procs.path()
            path.parent.mkdir(parents=True)
            path.write_text('{"%1": {"ports": [[3000, "next"]], "stopped": []}}')
            self.assertEqual(scan.view(time.time())["%1"]["ports"], [[3000, "next"]])
            self.assertEqual(scan.view(time.time() + vtabs.PROC_STALE + 1), {})


class WidgetTests(unittest.TestCase):
    def test_sgr_segments(self):
        segs = vtabs.sgr_segments("a\x1b[1;38;5;80mbc\x1b[0md\x07e", 4)
        self.assertEqual(segs, [("a", ""), ("bc", "1;38;5;80"), ("d", "")])

    def test_widget_fills_empty_rows_only(self):
        panes = [pane(pane_title="✳ One")]
        widget = [[("w1", "")], [("w2", "")]]
        rows = text(vtabs.build(panes, panes[0], 32, 8, widget=widget))
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[-2:], ["w1", "w2"])
        self.assertEqual(rows[2:6], [""] * 4)
        # Not enough room: first lines first, never pushing windows out.
        rows = text(vtabs.build(panes, panes[0], 32, 4, widget=widget))
        self.assertEqual(rows[1:], ["▌1 One", "", "w1"])
        self.assertNotIn("w1", text(vtabs.build(panes, panes[0], 32, 3, widget=widget)))

    def test_widget_plugins_run_in_background_and_show_cached_line(self):
        spec = importlib.util.spec_from_file_location("vtabs_widget", WIDGET)
        widget = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(widget)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": f"{tmp}/cfg", "XDG_CACHE_HOME": f"{tmp}/cache"}
        ):
            plugdir = widget.plugin_dir()
            plugdir.mkdir(parents=True)
            exe = plugdir / "10-hello"
            exe.write_text("#!/bin/sh\necho 'hello 1h'\necho second\n")
            exe.chmod(0o755)
            (plugdir / "20-not-executable").write_text("#!/bin/sh\necho nope\n")
            now = time.time()
            self.assertEqual(widget.plugins(now), [])
            out = widget.cache_dir() / "widget.d" / "10-hello.txt"
            for _ in range(100):
                if out.exists():
                    break
                time.sleep(0.05)
            lock = out.with_suffix(".lock")
            for _ in range(100):
                if not lock.exists():
                    break
                time.sleep(0.05)
            self.assertEqual([vtabs.SGR.sub("", line) for line in widget.plugins(time.time())], ["hello 1h"])
            # A stale line is dropped, and a run attempted within PLUGIN_TTL is not retried.
            old = now - widget.PLUGIN_MAX_AGE - 10
            os.utime(out, (old, old))
            self.assertEqual(widget.plugins(now), [])
            self.assertFalse(lock.exists())

    def test_widget_failing_plugin_is_not_respawned_every_render(self):
        spec = importlib.util.spec_from_file_location("vtabs_widget", WIDGET)
        widget = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(widget)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": f"{tmp}/cfg", "XDG_CACHE_HOME": f"{tmp}/cache"}
        ), patch.object(widget.subprocess, "Popen") as popen:
            plugdir = widget.plugin_dir()
            plugdir.mkdir(parents=True)
            exe = plugdir / "fails"
            exe.write_text("#!/bin/sh\nexit 1\n")
            exe.chmod(0o755)
            now = time.time()
            widget.plugins(now)
            widget.plugins(now + 30)
            self.assertEqual(popen.call_count, 1)
            widget.plugins(now + widget.PLUGIN_TTL + 1)
            self.assertEqual(popen.call_count, 2)

    def test_widget_plugin_output_counts_at_exit_and_timeout_kills_its_children(self):
        spec = importlib.util.spec_from_file_location("vtabs_widget", WIDGET)
        widget = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(widget)
        with tempfile.TemporaryDirectory() as tmp:
            out, lock = Path(tmp, "p.txt"), Path(tmp, "p.lock")
            quick = Path(tmp, "quick")
            quick.write_text("#!/bin/sh\n(sleep 5 &)\necho ready\n")
            quick.chmod(0o755)
            began = time.time()
            widget.run_plugin(str(quick), str(out), str(lock))
            self.assertLess(time.time() - began, 3)
            self.assertEqual(out.read_text().strip(), "ready")
            self.assertFalse(lock.exists())
            slow = Path(tmp, "slow")
            marker = Path(tmp, "child-alive")
            slow.write_text(f"#!/bin/sh\n(sleep 2; touch {marker}) &\nsleep 30\n")
            slow.chmod(0o755)
            with patch.object(widget, "PLUGIN_TIMEOUT", 0.5):
                widget.run_plugin(str(slow), str(out), str(lock))
            time.sleep(2.5)
            self.assertFalse(marker.exists())
            self.assertEqual(out.read_text().strip(), "ready")

    def test_widget_cost_never_rounds_to_zero(self):
        spec = importlib.util.spec_from_file_location("vtabs_widget", WIDGET)
        widget = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(widget)
        for cost, want in [("0.40", "1 session $0.40"), ("0", "1 session"), ("12.6", "1 session $13"),
                           ("0.003", "1 session <$0.01"), ("0.006", "1 session $0.01")]:
            state = {"windows": [{"state": "seen", "claude": {"cost_usd": cost}}]}
            self.assertEqual(vtabs.SGR.sub("", widget.agents(state)), want, cost)

    def test_default_widget_script(self):
        now = 10_000
        state = {
            "now": now, "width": 40, "limits": {"seven_day_pct": "80.4"},
            "windows": [
                {"target": "$0:@1", "session": "main", "index": "1", "label": "Older finish",
                 "state": "seen", "since": str(now - 600), "host": None,
                 "claude": {"model": "Opus", "context_pct": "27", "cost_usd": "1.50",
                            "cache_expires_at": "0"}},
                {"target": "$0:@2", "session": "main", "index": "2", "label": "Here",
                 "state": "working", "since": str(now - 5), "host": None,
                 "claude": {"model": "Opus 5.5", "context_pct": "27", "cost_usd": "7.46",
                            "cache_expires_at": f"{now + 3300}.25"}},
                {"target": "remote|b|s|@3", "session": "s", "index": "1", "label": "Remote one",
                 "state": "blocked", "since": str(now - 120), "host": "b",
                 "claude": None},
            ],
        }  # fmt: skip
        env = {**os.environ, "AW_URL": "http://127.0.0.1:9", "XDG_CACHE_HOME": tempfile.mkdtemp()}
        self.addCleanup(shutil.rmtree, env["XDG_CACHE_HOME"], True)
        out = subprocess.run(
            [sys.executable, str(WIDGET)], input=json.dumps(state), env=env,
            capture_output=True, text=True, check=True,
        ).stdout  # fmt: skip
        plain = [vtabs.SGR.sub("", line) for line in out.splitlines()]
        self.assertEqual(plain, ["7d 80% · 2 sessions $9 · 1 working"])  # AW unreachable: no AW line  # fmt: skip


def agent_window(i, title, state, since, **kw):
    """An agent pane in window @i, not the one shown."""
    return pane(window_id=f"@{i}", window_index=str(i), pane_id=f"%{i}", window_active="0",
                pane_title=f"✳ {title}", pane_current_command="claude", state=state,
                since=str(since), **kw)  # fmt: skip


class RecentStripTests(unittest.TestCase):
    def setUp(self):
        # Real time: state_of() reads the clock (a long "waiting" is done).
        self.NOW = int(time.time())
        patch.object(vtabs, "_opt_cache", {}).start()
        self.addCleanup(patch.stopall)
        self.side = pane(pane_id="%0", sidebar=True)
        self.me = pane(pane_id="%1", pane_title="✳ Here", pane_current_command="claude",
                       state="done", since=str(self.NOW - 5))  # fmt: skip

    def build(self, *others, rows=30, cols=32, **kw):
        return vtabs.build([self.side, self.me, *others], self.side, cols, rows, now=self.NOW, **kw)

    def strip(self, rows):
        lines = text(rows)
        at = next((i for i, line in enumerate(lines) if line.startswith(" recent ─")), None)
        return [] if at is None else lines[at + 1 :]

    def test_fresh_ended_windows_newest_first_at_the_bottom(self):
        now = self.NOW
        others = [
            agent_window(2, "Seen a bit ago", "done", now - 300, seen=str(now - 300)),
            agent_window(3, "Asks you", "done", now - 40, **{"@agent-ask": str(now - 40)}),
            agent_window(4, "Just finished", "done", now - 10),
            agent_window(5, "Blocked", "blocked", now - 500),
            agent_window(6, "Errored", "error", now - 200),
            agent_window(7, "Too old", "done", now - vtabs.RECENT_FRESH),
            agent_window(8, "Busy", "working", now - 1),
            agent_window(9, "Background", "waiting", now - 1),
            agent_window(10, "Idle", "idle", now - 1),
        ]
        rows = self.build(*others)
        self.assertEqual(len(rows), 30)
        strip = self.strip(rows)
        # At most RECENT_MAX, newest first; the window shown here is not news.
        self.assertEqual(strip, [
            "  ✳ Just finished         now +",
            "  ✳ Asks you              now ?",
            "  ✳ Errored                3m x",
            "  ✳ Seen a bit ago         5m +",
            "  ✳ Blocked                8m !",
        ])  # fmt: skip
        self.assertEqual(rows[-1][0][-1], ("!", "1;38;5;221"))
        # Seen stays dim, as in its window row.
        seen = next(r for r in rows if "Seen a bit ago" in "".join(t for t, _ in r[0]) and r[1] and rows.index(r) > 20)
        self.assertEqual(seen[0][-1], ("+", "1;38;5;242"))
        # Clickable like the window rows: same targets.
        self.assertEqual([r[1] for r in rows[-5:]], ["$0:@4", "$0:@3", "$0:@6", "$0:@2", "$0:@5"])
        self.assertTrue(all(not r[2] for r in rows[-6:]))  # never the selection

    def test_nothing_fresh_takes_no_rows(self):
        old = agent_window(2, "Old", "done", self.NOW - 4000)
        busy = agent_window(3, "Busy", "working", self.NOW - 10)
        lines = text(self.build(old, busy))
        self.assertEqual(len(lines), 4)  # header + 3 windows, no padding
        self.assertFalse(any("recent" in line for line in lines))
        # The only fresh window is this one: nothing elsewhere happened.
        self.assertEqual(len(text(self.build())), 2)

    def test_strip_size_follows_what_is_fresh_and_the_height(self):
        others = [agent_window(i, f"T{i}", "done", self.NOW - i) for i in range(2, 9)]
        self.assertEqual(len(self.strip(self.build(*others[:2]))), 2)
        self.assertEqual(len(self.strip(self.build(*others))), vtabs.RECENT_MAX)
        # A short sidebar: at most a third of it, the list keeps the rest.
        rows = self.build(*others, rows=12)
        self.assertEqual(len(rows), 12)
        self.assertEqual(len(self.strip(rows)), 3)
        self.assertEqual(self.strip(self.build(*others, rows=5)), [])
        # Focused: the key hint stays last, below the strip.
        lines = text(self.build(*others, focused=True))
        self.assertTrue(lines[-1].startswith(" ↑↓ switch"))
        self.assertTrue(lines[-2].startswith("  ✳ T"))

    def test_widget_sits_above_the_strip(self):
        fresh = agent_window(2, "Fresh", "done", self.NOW - 30)
        lines = text(self.build(fresh, rows=12, widget=[[("w1", "")]]))
        self.assertEqual(lines[-3:], ["w1", " recent ───────────────────────", "  ✳ Fresh                 now +"])

    def test_option_sets_or_disables_freshness(self):
        fresh = agent_window(2, "Two minutes", "done", self.NOW - 120)
        self.assertEqual(len(self.strip(self.build(fresh))), 1)
        vtabs._opt_cache["@vtabs-recent"] = "60"
        self.assertEqual(self.strip(self.build(fresh)), [])
        vtabs._opt_cache["@vtabs-recent"] = "0"
        self.assertEqual(self.strip(self.build(agent_window(2, "x", "done", self.NOW - 1))), [])

    def test_signature_changes_when_an_entry_goes_stale(self):
        # A limit that is not whole minutes: the age text alone would not
        # change when the entry drops out, so hidden frames would keep it.
        vtabs._opt_cache["@vtabs-recent"] = "90"
        a = agent_window(2, "A", "done", 1000)
        sig = lambda now: vtabs.shown_signature([a], {}, [], {}, now)  # noqa: E731
        self.assertEqual(age_now := vtabs.age("1000", 1089), vtabs.age("1000", 1090))
        self.assertTrue(age_now)
        self.assertNotEqual(sig(1089), sig(1090))
        r = remote_pane(session_name="work", window_id="@5", state="done", since="1000")
        local = pane(pane_current_command="ssh")
        view = {key(local): {"host": "box", "session": "work", "panes": [r]}}
        rsig = lambda now: vtabs.shown_signature([local], view, [], {}, now)  # noqa: E731
        self.assertNotEqual(rsig(1089), rsig(1090))

    def test_signature_changes_when_the_strip_reorders(self):
        # A finished 30 s ago, B 10 s ago; A finishes another turn: same
        # state, label and age ("now"), but A now comes first in the strip.
        now = self.NOW

        def sig(a_since, now=now):
            a = agent_window(2, "A", "done", a_since)
            b = agent_window(3, "B", "done", now - 10)
            return vtabs.shown_signature([a, b], {}, [], {}, now)

        self.assertEqual(vtabs.age(str(now - 30), now), vtabs.age(str(now - 1), now))
        self.assertNotEqual(sig(now - 30), sig(now - 1))
        # Outside the strip, the exact time is not part of it: no extra repaints.
        old = vtabs.RECENT_FRESH + 3600
        self.assertEqual(sig(now - old), sig(now - old - 5))
        r = lambda since: remote_pane(session_name="work", window_id="@5", pane_pid="505",  # noqa: E731
                                      state="done", since=str(since))
        local = pane(pane_current_command="ssh")
        rsig = lambda since: vtabs.shown_signature(  # noqa: E731
            [local], {key(local): {"host": "box", "session": "work", "panes": [r(since)]}}, [], {}, now)
        self.assertNotEqual(rsig(now - 30), rsig(now - 1))
        self.assertEqual(rsig(now - old), rsig(now - old - 5))

    def test_remote_windows_listed_one_by_one(self):
        now = self.NOW
        ssh = pane(window_id="@2", window_index="2", pane_id="%2", window_active="0",
                   pane_current_command="ssh")  # fmt: skip
        ssh2 = pane(window_id="@3", window_index="3", pane_id="%3", window_active="0",
                    pane_current_command="ssh")  # fmt: skip
        rpanes = [
            remote_pane(session_name="work", window_id="@5", window_index="1", pane_id="%5",
                        pane_pid="505", pane_title="✳ Remote done", pane_current_command="claude",
                        state="done", since=str(now - 60)),
            remote_pane(session_name="work", window_id="@6", window_index="2", pane_id="%6",
                        pane_pid="506", window_active="0", pane_title="✳ Remote asks", pane_current_command="claude",
                        state="done", since=str(now - 20), **{"@agent-ask": str(now - 20)}),
            remote_pane(session_name="other", window_id="@7", pane_id="%7", pane_pid="507",
                        state="done", since=str(now - 10)),
        ]  # fmt: skip
        info = {"host": "box", "conn": ("--", "box"), "session": "work", "panes": rpanes}
        # Two windows into one host session (one server: they share panes,
        # as remote_servers groups them): each remote window once.
        remotes = {key(ssh): info, key(ssh2): dict(info)}
        rows = self.build(ssh, ssh2, remotes=remotes)
        self.assertEqual(self.strip(rows), ["  ✳ Remote asks           now ?", "  ✳ Remote done            1m +"])
        self.assertEqual(rows[-2][1], f"remote|box|work|@6|{key(ssh)}")
        # Inside the ssh window: the remote window it shows is the one here.
        side = pane(window_id="@2", window_index="2", pane_id="%9", window_active="0", sidebar=True)
        rows = vtabs.build([side, ssh], side, 32, 30, now=now, remotes={key(ssh): info})
        self.assertEqual(self.strip(rows), ["  ✳ Remote asks           now ?"])
        # Also while another ssh window shows the same session (the view
        # processed after this one must not add it back).
        for order in ((ssh2, ssh), (ssh, ssh2)):
            rows = vtabs.build([side, *order], side, 32, 30, now=now, remotes=remotes)
            self.assertEqual(self.strip(rows), ["  ✳ Remote asks           now ?"], order)
        # Nothing else fresh: no strip at all, not the window shown here.
        quiet = [rpanes[0], dict(rpanes[1], **{"@agent-state": "working"})]
        two = {key(ssh): dict(info, panes=quiet), key(ssh2): dict(info, panes=quiet)}
        lines = text(vtabs.build([side, ssh, ssh2], side, 32, 30, now=now, remotes=two))
        self.assertFalse(any(line.startswith(" recent") for line in lines), lines)

    def test_linked_windows_by_window_not_by_target(self):
        now = self.NOW
        # The window shown here, linked into a second session.
        linked_me = dict(self.me, session_id="$1", session_name="other", session_attached="0",
                         window_index="4", state="done", since=str(now - 5))  # fmt: skip
        mine = [self.side, self.me, linked_me]
        mine[1] = dict(self.me, **{"@agent-state-since": str(now - 5)})
        lines = text(vtabs.build(mine, self.side, 32, 30, now=now))
        self.assertFalse(any(line.startswith(" recent") for line in lines), lines)  # no rows
        # Another window, linked into both sessions: listed once.
        fresh = agent_window(2, "Linked", "done", now - 30)
        fresh2 = dict(fresh, session_id="$1", session_name="other", session_attached="0")
        rows = vtabs.build([*mine, fresh, fresh2], self.side, 32, 30, now=now)
        self.assertEqual(self.strip(rows), ["  ✳ Linked                now +"])

    def test_remote_window_shown_here_through_an_alias(self):
        # Two ssh windows into one server under two host names: the remote
        # window shown here is the same window in both views.
        now = self.NOW
        ssh = pane(window_id="@2", window_index="2", pane_id="%2", window_active="0",
                   pane_current_command="ssh")  # fmt: skip
        alias = pane(window_id="@3", window_index="3", pane_id="%3", window_active="0",
                     pane_current_command="ssh")  # fmt: skip
        side = pane(window_id="@2", window_index="2", pane_id="%9", window_active="0", sidebar=True)
        rpanes = [remote_pane(session_name="work", window_id="@5", pane_id="%5", pane_pid="505",
                              pane_title="✳ Shown here", pane_current_command="claude",
                              state="done", since=str(now - 20))]  # fmt: skip
        remotes = {
            key(ssh): {"host": "box", "conn": ("--", "box"), "session": "work", "panes": rpanes},
            key(alias): {"host": "box-alias", "conn": ("--", "box-alias"), "session": "work",
                         "panes": rpanes},
        }  # fmt: skip
        lines = text(vtabs.build([side, ssh, alias], side, 32, 30, now=now, remotes=remotes))
        self.assertFalse(any(line.startswith(" recent") for line in lines), lines)
        # From a local window, the remote window is listed once, not per alias.
        rows = self.build(ssh, alias, remotes=remotes)
        self.assertEqual(self.strip(rows), ["  ✳ Shown here            now +"])

    def test_same_window_and_pid_on_two_servers_are_two_entries(self):
        # Two machines can both have window @0 with a pane pid 505; they are
        # one server only when they share a pane key, as in the tree.
        now = self.NOW
        a = pane(window_id="@2", window_index="2", pane_id="%2", window_active="0",
                 pane_current_command="ssh")  # fmt: skip
        b = pane(window_id="@3", window_index="3", pane_id="%3", window_active="0",
                 pane_current_command="ssh")  # fmt: skip

        def poll(host, pane_id, title, since):
            r = remote_pane(session_name="work", window_id="@0", pane_id=pane_id, pane_pid="505",
                            pane_title=f"✳ {title}", pane_current_command="claude",
                            state="done", since=str(since))  # fmt: skip
            return {"host": host, "conn": ("--", host), "session": "work", "panes": [r]}

        remotes = {key(a): poll("host-a", "%0", "On A", now - 90),
                   key(b): poll("host-b", "%7", "On B", now - 10)}  # fmt: skip
        self.assertEqual(len(vtabs.remote_servers(remotes)), 2)
        rows = self.build(a, b, remotes=remotes)
        self.assertEqual(self.strip(rows), ["  ✳ On B                  now +", "  ✳ On A                   1m +"])
        # Inside host-a's window: only host-a's @0 is the one shown here.
        side = pane(window_id="@2", window_index="2", pane_id="%9", window_active="0", sidebar=True)
        rows = vtabs.build([side, a, b], side, 32, 30, now=now, remotes=remotes)
        self.assertEqual(self.strip(rows), ["  ✳ On B                  now +"])

    def test_click_on_strip_row_switches_to_that_window(self):
        bar = vtabs.Sidebar("%0")
        now = int(time.time())
        bar.panes = [
            pane(pane_id="%0", sidebar=True, pane_height="30"), pane(pane_id="%1"),
            agent_window(2, "Fresh", "done", now - 5),
        ]
        bar.me = bar.panes[0]
        tmux = patch.object(vtabs, "tmux").start()
        tmux.return_value.returncode = 0
        rows = vtabs.build(bar.panes, bar.me, 32, 30, focused=True)
        y = len(rows) - 1  # the strip's one entry, above the key hint
        self.assertEqual(rows[y - 1][1], "$0:@2")
        bar.keys(f"\x1b[<0;5;{y}M".encode())
        calls = [c.args for c in tmux.call_args_list]
        self.assertEqual(calls[-1][:3], ("switch-client", "-t", "$0:@2"))


class RecentOrderTests(unittest.TestCase):
    """The flat list, most recently active first (@vtabs-sort recent)."""

    def setUp(self):
        self.NOW = int(time.time())
        patch.object(vtabs, "_opt_cache", {}).start()
        self.addCleanup(patch.stopall)
        self.order = vtabs.RecentOrder()

    def window(self, n, state="", ago=None, session="main", **kw):
        return pane(
            session_id=f"${session}", session_name=session, window_id=f"@{session}{n}", window_index=str(n),
            window_active="0", pane_id=f"%{session}{n}", pane_title=f"✳ {session} {n}",
            pane_current_command="claude" if state else "fish", state=state,
            since="" if ago is None else str(self.NOW - ago), **kw,
        )  # fmt: skip

    def ids(self, panes):
        return [p["window_id"][1:] for p in panes]

    def apply(self, *panes, after=0, **kw):
        return self.order.apply(list(panes), kw.pop("remotes", {}), self.NOW + after, **kw)

    def tiers(self, panes):
        return {p["window_id"][1:]: p["tier"] for p in panes}

    def test_your_turn_then_working_then_the_rest_newest_first(self):
        got = self.apply(
            self.window(1), self.window(2, "done", 5000), self.window(3, "done", 60),
            self.window(4, "idle", 90000), self.window(5), self.window(6, "working", 7200),
            self.window(7, "waiting", 300), self.window(8, "error", 40),
            self.window(9, "waiting", 200, **{"@agent-ask": str(self.NOW - 200)}),
            self.window(1, "blocked", 30, session="fun"), self.window(2, "done", 2000, session="fun"),
        )  # fmt: skip
        self.assertEqual(
            self.ids(got),
            ["fun1", "main8", "main3", "main9", "main7", "main6", "fun2", "main2", "main4", "main1", "main5"],
        )
        self.assertEqual([p["tier"] for p in got], ["active"] * 4 + ["working"] * 2 + ["earlier"] * 5)

    def test_windows_keep_their_places_within_a_part(self):
        first = self.apply(
            self.window(1, "done", 300), self.window(2, "done", 200), self.window(3, "done", 100),
            self.window(4, "working", 900), self.window(5, "waiting", 500),
        )  # fmt: skip
        self.assertEqual(self.ids(first), ["main3", "main2", "main1", "main5", "main4"])
        # 1 answers a second short prompt, a monitor wakes 4 and it waits again.
        again = self.apply(
            self.window(1, "done", 1), self.window(2, "done", 200), self.window(3, "done", 100),
            self.window(4, "waiting", 2), self.window(5, "working", 4),
        )  # fmt: skip
        self.assertEqual(self.ids(again), self.ids(first))

    def test_a_short_turn_stays_active_and_a_long_one_moves_to_working(self):
        two = self.window(2, "done", 10)
        self.apply(self.window(1, "done", 60), two)
        prompted = self.window(1, "working", 0)
        for after, tier in ((1, "active"), (vtabs.SETTLE - 1, "active"), (vtabs.SETTLE, "working")):
            self.assertEqual(self.tiers(self.apply(prompted, two, after=after))["main1"], tier)
        # Turns and waits in a row count as one stretch.
        later = self.window(1, "waiting", -vtabs.SETTLE - 5)
        self.assertEqual(self.tiers(self.apply(later, two, after=vtabs.SETTLE + 10))["main1"], "working")
        # Done: your turn again, on top.
        done = self.window(1, "done", -200)
        self.assertEqual(self.ids(self.apply(done, two, after=201)), ["main1", "main2"])

    def test_a_quiet_window_that_starts_working_goes_to_working(self):
        self.apply(self.window(1, "done", 5000), self.window(2, "working", 400))
        got = self.apply(self.window(1, "working", 0), self.window(2, "working", 400))
        self.assertEqual(self.tiers(got), {"main1": "working", "main2": "working"})
        self.assertEqual(self.ids(got), ["main1", "main2"])

    def test_active_ends_after_a_quiet_time(self):
        panes = [self.window(1, "done", 800), self.window(2, "done", 100)]
        self.assertEqual(self.tiers(self.apply(*panes)), {"main1": "active", "main2": "active"})
        self.assertEqual(self.tiers(self.apply(*panes, after=200)), {"main1": "earlier", "main2": "active"})

    def test_held_order_moves_nothing_and_puts_new_windows_last(self):
        self.apply(self.window(1, "done", 5000), self.window(2, "done", 100))
        moved = [self.window(1, "done", 0), self.window(2, "done", 100), self.window(3, "done", 1)]
        self.assertEqual(self.ids(self.apply(*moved, hold=True)), ["main2", "main1", "main3"])
        self.assertEqual(self.ids(self.apply(*moved)), ["main1", "main3", "main2"])

    def test_an_ssh_window_is_placed_by_the_remote_session_it_shows(self):
        far = dict(pane(session_name="work", state="done", since=str(self.NOW - 10)), remote="box")
        other = dict(pane(session_name="else", state="working", since=str(self.NOW)), remote="box")
        ssh = self.window(2)
        info = {"host": "box", "session": "work", "panes": [other, far]}
        self.assertEqual(vtabs.agents_in([ssh], info), [far])
        self.assertEqual(vtabs.agents_in([ssh], dict(info, lost=True)), [])
        got = self.apply(self.window(1, "done", 60), ssh, remotes={vtabs.key(ssh): info})
        self.assertEqual(self.ids(got), ["main2", "main1"])
        self.assertEqual(got[0]["lead"], "")  # no pane of this server

    def test_session_tags(self):
        self.assertEqual(vtabs.session_tags(["main"]), {"main": ""})
        self.assertEqual(vtabs.session_tags(["main", "goldfish", "main"]), {"main": "m", "goldfish": "g"})
        self.assertEqual(
            vtabs.session_tags(["a", "aw", "fun", "fleet"]), {"a": "a", "aw": "aw", "fun": "fu", "fleet": "fl"}
        )
        self.assertEqual(vtabs.session_tags(["w1", "w2"]), {"w1": "w1:", "w2": "w2:"})

    def build(self, panes, me, rows=30, **kw):
        side = dict(me, pane_id="%side", sidebar=True)
        return vtabs.build([*panes, side], side, 40, rows, now=self.NOW, **kw)

    def test_a_window_shows_the_agent_that_put_it_there(self):
        old = self.window(1, "error", 200000)
        new = dict(self.window(1, "done", 60), pane_id="%new", pane_title="✳ Fresh")
        seen = dict(new, **{"@agent-seen": new["@agent-state-since"]})
        busy = dict(self.window(1, "working", 5000), pane_id="%busy", pane_title="✳ Busy")
        stale = dict(self.window(1, "done", 200000), pane_id="%stale", pane_title="✳ Stale")
        for agents, tier, label, age, behind in (
            ([old, new], "active", "Fresh", "1m", "error"),
            ([old, new, busy], "active", "Fresh", "1m", "error"),
            ([busy, seen], "active", "Fresh", "1m", ""),
            ([busy, stale], "working", "Busy", "1h", "done"),
            ([old, stale], "earlier", "main 1", "2d", "done"),
            ([new], "active", "Fresh", "1m", None),
        ):
            self.order.reset()
            panes = self.apply(*[dict(p) for p in agents])
            info = vtabs.row_info(panes)
            self.assertEqual((panes[0]["tier"], info["label"], info.get("behind")), (tier, label, behind))
            self.assertEqual(info["extra"], len(agents) - 1)
            row = self.build(panes, self.window(9))[1][0]
            self.assertRegex("".join(t for t, _ in row), rf"{label}.* {age} ")
            if len(agents) > 1:
                colour = vtabs.BADGES[behind][1] if behind else 242
                self.assertIn((f" +{len(agents) - 1}", f"38;5;{colour}"), row)
        # The tree still shows the most urgent one.
        self.assertEqual(vtabs.row_info([old, new])["state"], "error")

    def test_rows_are_one_list_with_session_tags_and_no_strip(self):
        panes = self.apply(
            self.window(1, "done", 5000), self.window(2, "done", 60), self.window(7, "done", 30, session="fun")
        )
        rows = self.build(panes, panes[1])
        lines = text(rows)
        self.assertTrue(lines[0].startswith(" active ─"))
        self.assertIn("f7 ✳ fun 7", lines[1])
        self.assertIn("m2 ✳ main 2", lines[2])
        self.assertTrue(lines[3].startswith(" earlier ─"))
        self.assertIn("m1 ✳ main 1", lines[4])
        self.assertEqual(len(lines), 5)  # no session headers, no strip
        self.assertEqual([r[1] for r in rows if r[1]], [vtabs.key(p) for p in panes])
        self.assertEqual([bool(r[2]) for r in rows], [False, False, True, False, False])

    def test_wide_session_names_keep_the_state_mark(self):
        panes = self.apply(
            self.window(1, "blocked", 60), self.window(2, "done", 60, session="日本語"),
            self.window(3, "done", 60, session="日本"),
        )  # fmt: skip
        rows = [segs for segs, target, _ in self.build(panes, panes[0]) if target]
        self.assertEqual(len(rows), 3)
        for segs in rows:
            self.assertEqual(vtabs.cells("".join(t for t, _ in segs)), 39)  # as in the tree
            self.assertIn(segs[-1][0], "!+")
        self.assertEqual(len({vtabs.cells(segs[1][0]) for segs in rows}), 1)

    def test_a_long_list_keeps_its_top(self):
        panes = self.apply(*[self.window(n, "done", n) for n in range(1, 31)])
        for at, last in ((0, " …"), (7, " …"), (8, " 9 ✳"), (29, "30 ✳")):
            lines = text(self.build(panes, panes[at], rows=10))
            self.assertEqual(len(lines), 10)
            self.assertIn(" 1 ✳ main 1", lines[1])
            self.assertIn(last, lines[-1])
        for rows in (1, 2, 3):
            shown = self.build(panes, panes[20], rows=rows)
            self.assertLessEqual(len(shown), rows)
            self.assertTrue(any(r[2] for r in shown))

    def test_a_long_list_keeps_the_remote_window_you_are_in(self):
        def remote(n, **kw):
            base = pane(session_name="work", window_id=f"@r{n}", window_index=str(n), pane_id=f"%r{n}",
                        window_active="0", pane_title=f"far {n}", **kw)  # fmt: skip
            return dict(base, remote="box")

        for before in range(4, 14):
            for shown in (1, 3):
                ssh = self.window(50)
                ssh.update(pane_title="[work:1] x", pane_current_command="ssh", window_active="1")
                far = [dict(remote(n), window_active="1" if n == shown else "0") for n in range(1, 4)]
                remotes = {vtabs.key(ssh): {"host": "box", "session": "work", "panes": far, "conn": ("--", "box")}}
                others = [self.window(n, "done", 2000 + n) for n in range(1, before + 1)]
                self.order.reset()
                panes = self.apply(*others, ssh, *[self.window(n) for n in range(60, 65)], remotes=remotes)
                for rows in (1, 2, 3, 4, 10):
                    out = self.build(panes, ssh, rows=rows, remotes=remotes)
                    lines = text(out)
                    where = (before, shown, rows, lines)
                    self.assertLessEqual(len(out), rows, where)
                    self.assertEqual([f"far {shown}" in text([r])[0] for r in out if r[2] is True], [True], where)
                    self.assertEqual(len(lines), len(set(lines)), where)  # no row twice
                    if rows == 10:
                        self.assertEqual(sum(r[2] == "parent" for r in out), 1, where)
                        self.assertIn(" 1 ✳ main 1", lines[1])

    def test_arrow_keys_follow_the_list(self):
        panes = self.apply(self.window(1, "done", 500), self.window(2, "done", 10), self.window(3, "done", 5000))
        self.assertEqual([w.rsplit("@")[-1] for w in vtabs.window_order(panes)], ["main2", "main1", "main3"])

    def test_s_switches_and_remembers(self):
        bar = vtabs.Sidebar("%side")
        me = self.window(1, "done", 10)
        bar.me = dict(me, pane_id="%side", sidebar=True)
        bar.panes, bar.last_rows = [bar.me, me], []
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
                patch.object(vtabs, "tmux") as run:
            for mode in ("recent", "tree"):
                bar.keys(b"s")
                run.assert_called_with("set-option", "-g", "@vtabs-sort", mode)
                self.assertEqual(vtabs.sort_mode(), mode)
                self.assertEqual(vtabs.sort_file().read_text(), mode + "\n")
            # A new server takes it up, unless its config already chose.
            vtabs.sort_file().write_text("recent\n")
            run.reset_mock()
            with patch.object(vtabs, "option", return_value="tree"):
                vtabs.restore_sort()
            run.assert_not_called()
            with patch.object(vtabs, "option", return_value=""):
                vtabs.restore_sort()
            run.assert_called_once_with("set-option", "-g", "@vtabs-sort", "recent")

    def test_signature_changes_with_order_and_tier(self):
        def sig(panes):
            return vtabs.shown_signature(panes, {}, [], {}, self.NOW)

        a, b = self.window(1, "done", 50), self.window(2, "done", 55)
        tree = sig([dict(a), dict(b)])
        listed = [dict(a, tier="active"), dict(b, tier="active")]
        self.assertNotEqual(tree, sig(listed))
        self.assertNotEqual(sig(listed), sig(listed[::-1]))
        self.assertNotEqual(sig(listed), sig([listed[0], dict(b, tier="earlier")]))


class InputTests(unittest.TestCase):
    def setUp(self):
        self.bar = vtabs.Sidebar("%0")
        self.bar.panes = [
            pane(pane_id="%0", sidebar=True), pane(pane_id="%1"),
            pane(pane_id="%2", window_id="@2", window_index="2", sidebar=True),
            pane(pane_id="%3", window_id="@2", window_index="2"),
        ]
        self.bar.me = self.bar.panes[0]
        self.tmux = patch.object(vtabs, "tmux").start()
        self.addCleanup(patch.stopall)
        self.tmux.return_value.returncode = 0

    def test_g_jumps_to_latest_and_drops_the_rest(self):
        with patch.object(vtabs, "jump_latest", return_value="$0:@2") as latest:
            self.bar.keys(b"gj")
        latest.assert_called_once_with(self.bar.panes, "$0:@1")
        calls = [c.args for c in self.tmux.call_args_list]
        self.assertEqual(calls[0], ("last-pane", "-t", "%0"))
        self.assertEqual(calls[-1][:3], ("switch-client", "-t", "$0:@2"))
        self.assertEqual(sum(c[0] == "switch-client" for c in calls), 1)

    def test_click_on_remote_row_selects_remote_then_local_window(self):
        target = "remote|box|work|@5|$0:@2"
        self.bar.remotes = {"$0:@2": {"conn": ("--", "box")}}
        rows = [([("x", "")], None, False), ([("r", "")], target, False)]
        with patch.object(vtabs, "build", return_value=rows), \
                patch.object(vtabs, "remote_select") as select:
            self.bar.keys(b"\x1b[<0;5;2M")
        select.assert_called_once_with(target, ("--", "box"))
        calls = [c.args for c in self.tmux.call_args_list]
        self.assertEqual(calls[0], ("last-pane", "-t", "%0"))
        self.assertEqual(calls[-1][:3], ("switch-client", "-t", "$0:@2"))

    def test_clicks_in_a_mixed_window_focus_the_pane_the_row_names(self):
        # Window 1: sidebar %0, a local agent %1, ssh %5. Window 2: %2, %3.
        self.bar.panes[1:2] = [
            pane(pane_id="%1", pane_current_command="claude", pane_title="✳ Local task", state="done"),
            pane(pane_id="%5", pane_current_command="ssh", pane_active="0"),
        ]
        info = {"host": "box", "session": "work", "conn": ("--", "box"), "pane": "%5",
                "panes": [remote_pane(session_name="work", window_id="@5", window_active="1")]}
        self.bar.remotes = {"$0:@1": info}
        for side in ("%0", "%2"):  # clicked in the window's own sidebar, and in another's
            me = next(p for p in self.bar.panes if p["pane_id"] == side)
            self.bar.pane, self.bar.me = side, me
            rows = vtabs.build(self.bar.panes, me, 40, 20, remotes=self.bar.remotes)
            for line, want in (("Local task", "%1"), ("⇄ box · work", "%5"), ("↳", "%5")):
                with self.subTest(side=side, row=line), patch.object(vtabs, "remote_select") as select:
                    y = next(i for i, t in enumerate(text(rows)) if line in t) + 1
                    self.tmux.reset_mock()
                    self.bar.last_rows = rows
                    self.bar.keys(f"\x1b[<0;5;{y}M".encode())
                    calls = [c.args for c in self.tmux.call_args_list]
                    self.assertEqual(calls[0], ("last-pane", "-t", side))
                    self.assertEqual(calls[-1][-3:], ("select-pane", "-t", want))
                    self.assertEqual("switch-client" in calls[-1], side == "%2")
                    self.assertEqual(select.called, line == "↳")

    def test_split_arrow_and_mouse_sequences_are_buffered(self):
        self.bar.keys(b"\x1b[")
        self.tmux.assert_not_called()
        self.bar.keys(b"B")
        self.assertEqual(self.tmux.call_args.args[:3], ("switch-client", "-t", "$0:@2"))
        self.tmux.reset_mock()
        self.bar.keys(b"\x1b[<0;5;")
        self.tmux.assert_not_called()
        self.bar.keys(b"2M")
        self.assertTrue(self.tmux.called)

    def test_burst_navigation_crosses_window_without_sidebar(self):
        self.bar.panes = [p for p in self.bar.panes if p["pane_id"] != "%2"] + [
            pane(pane_id="%4", window_id="@3", window_index="3", sidebar=True),
            pane(pane_id="%5", window_id="@3", window_index="3"),
        ]
        for data in (b"jj", b"2j"):
            with self.subTest(data=data):
                self.tmux.reset_mock()
                self.bar.keys(data)
                self.assertEqual(self.tmux.call_args.args[:3], ("switch-client", "-t", "$0:@3"))
        # Enter after landing on a real pane must not toggle that window's
        # last pane, nor return focus in the source sidebar's window.
        self.tmux.reset_mock()
        self.bar.keys(b"j\r")
        self.tmux.assert_called_once_with("switch-client", "-t", "$0:@2")

    def test_burst_navigation_then_back_uses_destination_pane(self):
        self.bar.keys(b"j\r")
        self.assertEqual(self.tmux.call_args_list[0].args[:3], ("switch-client", "-t", "$0:@2"))
        self.assertEqual(self.tmux.call_args_list[-1].args, ("last-pane", "-t", "%2"))

    def test_navigation_then_delayed_escape_uses_destination(self):
        self.bar.keys(b"j\x1b")
        self.bar.keys(b"", flush=True)
        self.assertEqual(self.tmux.call_args.args, ("last-pane", "-t", "%2"))

    def test_partial_mouse_survives_escape_flush(self):
        self.bar.keys(b"\x1b[<0;5;")
        self.bar.keys(b"", flush=True)
        self.tmux.assert_not_called()
        self.assertEqual(self.bar.pending, b"\x1b[<0;5;")
        self.bar.keys(b"2M")
        self.tmux.assert_called_once_with("last-pane", "-t", "%0")

    def test_mouse_after_navigation_uses_receiving_pane_coordinates(self):
        self.bar.keys(b"j\x1b[<0;5;")
        self.tmux.reset_mock()
        self.bar.keys(b"2M")
        # Row 2 on the receiving sidebar is its own window. Return focus in
        # that pane AND switch the client back from the keyboard destination.
        self.assertIn(("last-pane", "-t", "%0"), [call.args for call in self.tmux.call_args_list])
        self.assertEqual(self.tmux.call_args_list[-1].args[:3], ("switch-client", "-t", "$0:@1"))

    def test_fragmented_mouse_keeps_original_layout_after_update(self):
        self.bar.panes += [
            pane(pane_id="%4", window_id="@3", window_index="3", sidebar=True),
            pane(pane_id="%5", window_id="@3", window_index="3"),
        ]
        self.bar.pane = "%2"
        self.bar.me = self.bar.panes[2]
        for record in self.bar.panes:
            record["pane_height"] = "4"
        self.bar.keys(b"j\x1b[<0;5;")
        # Model update() observing an external focus change between reads.
        # Row 2 was window 2 in the focused, scrolled frame, not window 1.
        self.bar.me = dict(self.bar.me, window_active="0")
        self.bar.keys(b"2M")
        switches = [call.args[:3] for call in self.tmux.call_args_list if call.args[0] == "switch-client"]
        self.assertEqual(switches[-1], ("switch-client", "-t", "$0:@2"))

    def test_ignored_mouse_after_navigation_preserves_destination(self):
        for chunks in ((b"j\x1b[<0;5;10M\r",), (b"j\x1b[<0;5;", b"10M\r")):
            with self.subTest(chunks=chunks):
                self.tmux.reset_mock()
                for chunk in chunks:
                    self.bar.keys(chunk)
                self.assertEqual(self.tmux.call_args.args, ("last-pane", "-t", "%2"))

    def test_mouse_destination_after_navigation_selects_real_pane(self):
        # The snapshot predates move() selecting window 2's sidebar. Its
        # previously active real pane is not necessarily the first real pane.
        self.bar.panes[2]["pane_active"] = "0"
        self.bar.panes[3]["pane_active"] = "0"
        self.bar.panes.append(pane(pane_id="%4", window_id="@2", window_index="2"))
        self.bar.keys(b"j\x1b[<0;5;3M")
        self.assertEqual(
            self.tmux.call_args.args,
            ("switch-client", "-t", "$0:@2", ";", "select-pane", "-t", "%4"),
        )

    def test_exit_discards_trailing_partial_input(self):
        for action in (b"\r", b"j\r", b"\x1b[<0;5;2M"):
            for suffix in (b"\x1b", b"\x1b[", b"\x1b[<0;5;"):
                with self.subTest(action=action, suffix=suffix):
                    self.tmux.reset_mock()
                    self.bar.keys(action + suffix)
                    calls = self.tmux.call_args_list[:]
                    self.assertEqual(self.bar.pending, b"")
                    self.assertIsNone(self.bar.pending_rows)
                    self.bar.keys(b"", flush=True)
                    self.assertEqual(self.tmux.call_args_list, calls)

    def test_lone_escape_is_delayed_then_returns_focus(self):
        self.bar.keys(b"\x1b")
        self.tmux.assert_not_called()
        self.bar.keys(b"", flush=True)
        self.tmux.assert_called_once_with("last-pane", "-t", "%0")


class RefTests(unittest.TestCase):
    """@agent-refs (agent_refs.py via statusline.py): row labels and find."""

    def row(self, cols=40, **kw):
        p = pane(pane_title="✳ Task", pane_current_command="claude", state="working", since="990", **kw)
        return vtabs.build([p], p, cols, 5, now=1000)[1][0]

    def test_row_shows_the_newest_acted_ref(self):
        refs = {"@agent-refs": "o/r#9:v:999 o/app#12:a:998 o/r#3:a:900"}
        segs = self.row(**refs)
        self.assertIn((" app#12", "38;5;109"), segs)
        self.assertEqual(cells_of(segs), 40 - 1)  # same width as without
        # Narrow: just the number, then nothing; the title keeps MIN_LABEL columns.
        self.assertIn((" #12", "38;5;109"), self.row(cols=26, **refs))
        self.assertFalse(any(t.startswith(" #") for t, _ in self.row(cols=20, **refs)))
        for cols in range(13, 30):
            self.assertLessEqual(cells_of(self.row(cols=cols, **refs)), cols, cols)
        # Viewed only, or no agent any more (agy has no session-end hook): no ref.
        self.assertEqual(vtabs.shown_ref(pane(state="working", **{"@agent-refs": "o/r#9:v:999"})), "")
        self.assertEqual(vtabs.pane_refs(pane(**refs)), [])
        # Left by a Claude Code killed before SessionEnd, under another harness
        # or program now: not this session's.
        for command, tag in (("Python", "gptme"), ("codex", ""), ("vim", "")):
            p = pane(pane_current_command=command, state="working", **refs, **{"@agent-harness": tag})
            self.assertEqual(vtabs.pane_refs(p), [], command)
        self.assertEqual(len(vtabs.pane_refs(pane(pane_current_command="agy", state="working", **refs))), 3)
        # Hidden sidebars repaint when only the ref changes, also on remote rows.
        a = pane(pane_title="✳ Task", pane_current_command="claude", state="working", **refs)
        b = dict(a, **{"@agent-refs": "o/r#4:a:999"})
        self.assertNotEqual(vtabs.shown_signature([a], {}, [], {}, 1000), vtabs.shown_signature([b], {}, [], {}, 1000))
        view = lambda rp: {"$0:@1": {"host": "box", "session": "main", "panes": [rp]}}  # noqa: E731
        ra, rb = remote_pane(**a), remote_pane(**b)
        self.assertNotEqual(vtabs.shown_signature([], view(ra), [], {}, 1000),
                            vtabs.shown_signature([], view(rb), [], {}, 1000))

    def test_parse_ref(self):
        for text, want in [
            ("https://github.com/Acme/App/pull/12/files#diff-1", ("acme", "app", "12")),
            ("github.com/o/r/issues/3", ("o", "r", "3")),
            ("o/r#5", ("o", "r", "5")),
            ("app#7", ("", "app", "7")),
            (" o/r#5\n", ("o", "r", "5")),
            ("#7", None),
            ("https://github.com/o/r", None),
        ]:
            self.assertEqual(vtabs.parse_ref(text), want, text)

    def test_find_prefers_acted_then_newest_and_reaches_remote_sessions(self):
        viewer = pane(pane_id="%1", window_id="@1", pane_current_command="claude", state="done", **{"@agent-refs": "o/app#12:v:999"})
        actor = pane(pane_id="%2", window_id="@2", pane_current_command="claude", state="done", **{"@agent-refs": "o/app#12:a:500"})
        other = pane(pane_id="%3", window_id="@3", pane_current_command="claude", state="done", **{"@agent-refs": "x/app#12:a:999"})
        gone = pane(pane_id="%4", window_id="@4", **{"@agent-refs": "o/app#12:a:999"})  # agent exited
        found = vtabs.find_matches(("o", "app", "12"), [viewer, actor, other, gone], {})
        self.assertEqual([m[2]["pane_id"] for m in found], ["%2", "%1"])
        self.assertEqual(found[0][3], "$0:@2")
        # repo#N matches any owner.
        self.assertEqual(len(vtabs.find_matches(("", "app", "12"), [viewer, actor, other], {})), 3)
        # Remote: only the session its ssh window shows (one it can select).
        shown = remote_pane(session_name="work", window_id="@5", pane_current_command="claude", state="working", **{"@agent-refs": "o/app#12:a:999"})
        hidden = remote_pane(session_name="else", window_id="@6", pane_current_command="claude", state="working", **{"@agent-refs": "o/app#12:a:999"})
        remotes = {"$0:@9": {"host": "box", "session": "work", "panes": [shown, hidden]}}
        found = vtabs.find_matches(("o", "app", "12"), [actor], remotes)
        self.assertEqual(found[0][3], "remote|box|work|@5|$0:@9")
        self.assertEqual(len(found), 2)
        self.assertEqual(vtabs.find_matches(("o", "app", "12"), [], dict(remotes, **{"$0:@9": dict(remotes["$0:@9"], lost=True)})), [])


    def test_find_remote_selects_the_matched_pane_and_its_ssh_pane(self):
        ssh = pane(pane_id="%7", window_id="@9", pane_current_command="ssh")
        agent = remote_pane(session_name="work", window_id="@5", pane_id="%42", pane_active="0",
                            pane_current_command="claude", state="working", **{"@agent-refs": "o/app#12:a:999"})
        remotes = {"$0:@9": {"host": "box", "session": "work", "panes": [agent],
                             "conn": ("--", "box"), "pane": "%7"}}
        calls = []
        with patch.object(vtabs, "snapshot", return_value=[ssh]), \
                patch.object(vtabs.Shared, "read", return_value=remotes), \
                patch.object(vtabs, "remote_select", lambda *a: calls.append(("remote", *a))), \
                patch.object(vtabs, "tmux", lambda *a, **k: calls.append(("tmux", *a)) or types.SimpleNamespace(
                    returncode=0, stderr="")), \
                patch("sys.stdout"):
            vtabs.find("o/app#12")
        self.assertEqual(calls[0], ("remote", "remote|box|work|@5|$0:@9", ("--", "box"), "%42"))
        self.assertEqual(calls[1], ("tmux", "switch-client", "-t", "$0:@9", ";", "select-pane", "-t", "%7"))
        # The ssh command selects the window and then the pane.
        with patch.object(vtabs.subprocess, "Popen") as popen, patch.object(vtabs, "mark_remote_active"):
            vtabs.remote_select("remote|box|work|@5|$0:@9", ("--", "box"), "%42")
        self.assertTrue(popen.call_args[0][0][-1].endswith("select-window -t work:@5 ';' select-pane -t %42"))


    def test_mark_remote_active_reads_older_cache_layouts(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}):
            cache = vtabs.cache_dir()
            cache.mkdir(parents=True, exist_ok=True)
            old = vtabs.OLD_LAYOUTS[1]  # written by a sidebar from before @agent-refs
            rows = [remote_pane(session_name="work", window_id=w, window_active=a) for w, a in (("@1", "1"), ("@2", "0"))]
            (cache / "remote-k.tsv").write_text("".join(vtabs.SEP.join(r.get(f, "") for f in old) + "\n" for r in rows))
            vtabs.mark_remote_active("k", "work", "@2")
            panes = vtabs.parse_remote((cache / "remote-k.tsv").read_text(), "box")[0]
        self.assertEqual([(p["window_id"], p["window_active"]) for p in panes], [("@1", "0"), ("@2", "1")])


class SessionSearchTests(unittest.TestCase):
    """vtabs.py sessions: the lookup behind Raycast, prefix + j and voice."""

    def panes(self):
        agent = lambda pid, wid, title, **kw: pane(  # noqa: E731
            pane_id=pid, window_id=wid, window_index=wid[1:], pane_title=f"✳ {title}",
            pane_current_command="claude", **kw)  # fmt: skip
        return [
            pane(pane_id="%0", sidebar=True),
            agent("%1", "@1", "CI load optimization", state="done", since="900",
                  pane_current_path="/home/u/gptme", **{"@agent-session": "s-1"}),
            agent("%2", "@2", "Hogs script efficiency", state="working", since="950",
                  pane_current_path="/home/u/goldfish", **{"@agent-refs": "o/goldfish#999:a:940"}),
            pane(pane_id="%3", window_id="@3", window_index="3", pane_current_command="fish",
                 pane_current_path="/home/u/notes"),
        ]  # fmt: skip

    def test_entries_list_agents_newest_first_then_windows(self):
        rp = remote_pane(session_name="work", window_id="@5", pane_id="%5", pane_title="✳ Remote job",
                         pane_current_command="claude", state="done", since="999")
        remotes = {"$0:@3": {"host": "box", "conn": ("--", "box"), "session": "work",
                             "panes": [rp, dict(rp, session_name="other", pane_id="%6")]}}  # fmt: skip
        entries = vtabs.session_entries(self.panes(), remotes, 1000)
        self.assertEqual([e["title"] for e in entries], ["Remote job", "Hogs script efficiency", "CI load optimization"])
        self.assertEqual(entries[0]["where"], "box:work:1")
        self.assertTrue(entries[0]["target"].startswith("remote|box|work|@5|"))
        self.assertEqual(entries[2]["session_id"], "s-1")
        self.assertEqual(entries[2]["repo"], "gptme")
        self.assertIn("goldfish#999", entries[1]["keywords"])
        # State left by an agent that exited without SessionEnd: a shell, not a session.
        ghost = pane(pane_id="%9", window_id="@9", window_index="9", pane_current_command="fish",
                     state="done", since="999")
        self.assertNotIn("%9", [e["pane"] for e in vtabs.session_entries([ghost], {}, 1000)])
        self.assertEqual([e["kind"] for e in vtabs.session_entries([ghost], {}, 1000, windows_too=True)], ["window"])
        with_windows = vtabs.session_entries(self.panes(), {}, 1000, windows_too=True)
        self.assertEqual([(e["kind"], e["where"]) for e in with_windows][-1], ("window", "main:3"))
        self.assertEqual(len(with_windows), 3)  # agent windows are not listed again
        # A plain window whose sidebar has focus is still listed, by a real pane.
        focused_sidebar = self.panes() + [
            pane(pane_id="%7", window_id="@4", window_index="4", sidebar=True),
            pane(pane_id="%8", window_id="@4", window_index="4", pane_active="0", pane_current_command="vim"),
        ]
        last = vtabs.session_entries(focused_sidebar, {}, 1000, windows_too=True)[-1]
        self.assertEqual((last["where"], last["pane"]), ("main:4", "%8"))

    def test_linked_windows_and_shared_remotes_are_listed_once(self):
        panes = self.panes()
        # The CI window linked into a second, unattached session.
        panes.append(dict(panes[1], session_id="$1", session_name="other", session_attached="0"))
        rp = remote_pane(session_name="work", window_id="@5", pane_id="%5", pane_pid="55",
                         pane_title="✳ Remote job", pane_current_command="claude", state="done", since="999")
        info = {"host": "box", "conn": ("--", "box"), "session": "work", "panes": [rp]}
        remotes = {"$0:@3": info, "$0:@9": dict(info)}
        entries = vtabs.session_entries(panes, remotes, 1000, windows_too=True)
        self.assertEqual(sorted(e["pane"] for e in entries), ["%1", "%2", "%3", "%5"])
        self.assertEqual(next(e for e in entries if e["pane"] == "%1")["where"], "main:1")  # the viewed session
        self.assertEqual(vtabs.clear_winner(vtabs.search(entries, "remote job"))["pane"], "%5")
        self.assertEqual(vtabs.clear_winner(vtabs.search(entries, "ci load"))["pane"], "%1")

    def test_search_scores_word_starts_and_refs(self):
        entries = vtabs.session_entries(self.panes(), {}, 1000, windows_too=True)
        # "ci" starts a word in "CI load", only sits inside "efficiency".
        self.assertEqual([e["title"] for e in vtabs.search(entries, "ci")],
                         ["CI load optimization", "Hogs script efficiency"])
        self.assertEqual(vtabs.clear_winner(vtabs.search(entries, "ci"))["pane"], "%1")
        self.assertEqual([e["pane"] for e in vtabs.search(entries, "goldfish#999")], ["%2"])
        self.assertEqual([e["pane"] for e in vtabs.search(entries, "hogs goldfish")], ["%2"])
        self.assertEqual(vtabs.search(entries, "hogs gptme"), [])  # every word must appear
        self.assertEqual(len(vtabs.search(entries, "")), 3)
        tie = vtabs.search(entries, "claude")  # the harness of both: nothing to prefer
        self.assertEqual(tie[0]["score"], tie[1]["score"])
        self.assertIsNone(vtabs.clear_winner(tie))

    def test_remote_gptme_is_listed_without_its_harness_tag(self):
        # Remote polls carry FIELDS, which has no @agent-harness.
        rp = remote_pane(session_name="work", window_id="@5", pane_id="%5", pane_title="gptme task",
                         pane_current_command="Python", state="working", since="999")
        remotes = {"$0:@3": {"host": "box", "conn": ("--", "box"), "session": "work", "panes": [rp]}}
        entries = vtabs.session_entries([], remotes, 1000)
        self.assertEqual([(e["pane"], e["harness"]) for e in entries], [("%5", "gptme")])
        idle_python = dict(rp, **{"@agent-state": ""})
        remotes["$0:@3"]["panes"] = [idle_python]
        self.assertEqual(vtabs.session_entries([], remotes, 1000), [])

    def test_jump_to_a_remote_checks_the_window_still_shows_it(self):
        rp = remote_pane(session_name="work", window_id="@5", pane_id="%5")
        target = vtabs.remote_target("box", rp, "$0:@3")
        live = {"$0:@3": {"host": "box", "conn": ("--", "box"), "session": "work", "pane": "%3"}}
        with patch.object(vtabs, "remote_select") as select, \
                patch.object(vtabs, "tmux", return_value=subprocess.CompletedProcess([], 0, "", "")) as tmux:
            for remotes in ({}, {"$0:@3": dict(live["$0:@3"], lost=True, conn=None)},
                            {"$0:@3": dict(live["$0:@3"], host="other")},
                            {"$0:@3": dict(live["$0:@3"], session="ops")}):
                self.assertEqual(vtabs.jump_to(target, "%5", remotes).returncode, 1, remotes)
            select.assert_not_called()
            tmux.assert_not_called()
            self.assertEqual(vtabs.jump_to(target, "%5", live).returncode, 0)
            select.assert_called_once_with(target, ("--", "box"), "%5")

    def test_jump_goes_to_a_clear_match_and_refuses_a_tie(self):
        calls = []

        def fake(*args, check=False):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch.object(vtabs, "live_panes", return_value=self.panes()), \
                patch.object(vtabs.Shared, "read", return_value={}), \
                patch.object(vtabs, "tmux", fake), \
                patch("builtins.print"):
            vtabs.sessions("--query", "hogs", "--jump")
            self.assertEqual(calls[-1], ("switch-client", "-t", "$0:@2", ";", "select-pane", "-t", "%2"))
            calls.clear()
            with self.assertRaises(SystemExit) as cm:
                vtabs.sessions("--query", "claude", "--jump")
            self.assertEqual(cm.exception.code, 4)
            self.assertEqual(calls, [])
            with self.assertRaises(SystemExit) as cm:
                vtabs.sessions("--query", "nothing-like-this", "--jump")
            self.assertEqual(cm.exception.code, 1)


@unittest.skipUnless(shutil.which("tmux"), "tmux not installed")
class ServerCase(unittest.TestCase):
    """A tmux server of its own with vtabs loaded."""

    extra_env = {}

    def setUp(self):
        # A stuck test must fail loudly, not stall the suite (and CI) for good.
        faulthandler.dump_traceback_later(120, exit=True)
        self.addCleanup(faulthandler.cancel_dump_traceback_later)
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sock = os.path.join(self.tmp, "s")
        # Isolate state, cache, config (no real widget.d plugins), AW, and strip
        # TMUX/TMUX_PANE so tests run safely from inside a live tmux session.
        clean_env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        clean_env.update({
            "XDG_STATE_HOME": self.tmp,
            "XDG_CACHE_HOME": self.tmp,
            "XDG_CONFIG_HOME": self.tmp,
            "AW_URL": "http://127.0.0.1:9",
            **self.extra_env,
        })
        env = unittest.mock.patch.dict(os.environ, clean_env, clear=True)
        env.start()
        self.addCleanup(env.stop)
        conf = Path(self.tmp, "vtabs.conf")
        conf.write_text(CONF.read_text().replace("~/.tmux/vtabs.py", str(SCRIPT)))
        Path(self.tmp, "main.conf").write_text(
            f"set -g mouse on\nset -g base-index 1\nsource {conf}\n"
        )
        self.tmux(
            "-f", os.path.join(self.tmp, "main.conf"),
            "new-session", "-d", "-s", "main", "-x", "120", "-y", "30",
            "-c", self.tmp, "sleep 600",
        )  # fmt: skip
        self.addCleanup(self.tmux, "kill-server")
        # Labels come from the cwd: a short one keeps every row one line, so
        # the click test's row arithmetic does not depend on the checkout path.
        self.tmux("new-window", "-t", "main", "-c", self.tmp, "sleep 600")
        self.tmux("select-window", "-t", "main:1")

    def tmux(self, *args):
        return subprocess.run(
            ["tmux", "-S", self.sock, *args], capture_output=True, text=True, timeout=20
        ).stdout.strip()

    def vtabs(self, *args):
        subprocess.run([sys.executable, str(SCRIPT), self.sock, *args], check=True)

    def panes(self, target="main:1"):
        out = self.tmux(
            "list-panes", "-t", target, "-F",
            "#{pane_id} #{?#{||:#{@vtabs},#{m:*vtabs.py*,#{pane_start_command}}},side,main}"
            " #{pane_active} #{pane_width}",
        )  # fmt: skip
        return [line.split() for line in out.splitlines()]

    def wait_for(self, check, timeout=5):
        end = time.time() + timeout
        while time.time() < end:
            if check():
                return
            time.sleep(0.1)
        self.fail("condition not met")

    def sidebar(self, target="main:1"):
        return next(p[0] for p in self.panes(target) if p[1] == "side")


class ServerTests(ServerCase):
    def test_toggle_adds_and_removes_sidebars_without_stealing_focus(self):
        self.vtabs("toggle")
        for window in ("main:1", "main:2"):
            kinds = [(p[1], p[2], p[3]) for p in self.panes(window)]
            self.assertEqual(kinds[0], ("side", "0", "32"))
            self.assertEqual(kinds[1][:2], ("main", "1"))
        self.wait_for(lambda: "▾ main" in self.tmux("capture-pane", "-p", "-t", self.sidebar()))
        self.vtabs("toggle")
        self.wait_for(lambda: [p[1] for p in self.panes()] == ["main"])
        self.assertEqual(self.tmux("show", "-gv", "@vtabs-enabled"), "off")

    def test_hooks_new_window_and_tidy(self):
        self.vtabs("toggle")
        self.tmux("new-window", "-t", "main", "sleep 600")
        self.wait_for(lambda: [p[1] for p in self.panes("main:3")] == ["side", "main"])
        # Closing the last real pane closes the window, not leaving a sidebar.
        main = self.panes("main:3")[1][0]
        self.tmux("kill-pane", "-t", main)
        self.wait_for(lambda: self.tmux("list-windows", "-t", "main", "-F", "#I") == "1\n2")
        # Width is restored after the window resizes.
        self.tmux("resize-window", "-t", "main:1", "-x", "160")
        self.wait_for(lambda: self.panes()[0][3] == "32")

    def test_killed_sidebar_records_why(self):
        self.vtabs("toggle")
        side = self.sidebar()
        self.wait_for(lambda: "▾ main" in self.tmux("capture-pane", "-p", "-t", side))
        self.tmux("kill-pane", "-t", side)
        log = Path(self.tmp, "tmux-vtabs", "sidebar-exits.log")
        self.wait_for(lambda: log.exists() and f"{side} " in log.read_text())
        self.assertIn("signal SIGHUP", log.read_text())

    def test_chooser_empty_agent_title_falls_back_to_window_name(self):
        conf = (SCRIPT.parent / "agent-status.conf").read_text()
        binding = next(line for line in conf.splitlines() if line.startswith("bind-key w "))
        fmt = shlex.split(binding)[-1]
        # Evaluate the actual chooser format in a window row for an agent.
        fmt = fmt.replace("#{?window_format,", "#{?#{==:1,1},").replace("#{pane_current_command}", "claude")
        self.tmux("rename-window", "-t", "main:1", "fallback")
        self.tmux("select-pane", "-t", "main:1", "-T", "")
        self.assertEqual(self.tmux("display", "-p", "-t", "main:1", fmt), "fallback")
        self.tmux("select-pane", "-t", "main:1", "-T", "✳ Full agent title")
        self.assertEqual(self.tmux("display", "-p", "-t", "main:1", fmt), "Full agent title")

    def test_unzoom_adds_sidebar_skipped_while_zoomed(self):
        self.tmux("split-window", "-t", "main:1", "sleep 600")
        self.tmux("resize-pane", "-Z", "-t", "main:1")
        self.vtabs("toggle")
        self.assertFalse(any(p[1] == "side" for p in self.panes()))
        self.assertEqual(self.tmux("display", "-p", "-t", "main:1", "#{window_zoomed_flag}"), "1")
        self.tmux("resize-pane", "-Z", "-t", "main:1")
        self.wait_for(lambda: any(p[1] == "side" for p in self.panes()))
        self.assertEqual(sum(p[1] == "main" for p in self.panes()), 2)

    def test_resizing_window_with_sidebar_does_not_run_ensure(self):
        self.vtabs("toggle")
        self.wait_for(lambda: "▾ main" in self.tmux("capture-pane", "-p", "-t", self.sidebar()))
        # Keep the actual hook condition but replace its Python command with
        # a marker, so this detects needless process launches, not just splits.
        hook = next(line for line in CONF.read_text().splitlines() if line.startswith("set-hook -g after-resize-pane"))
        args = shlex.split(hook)
        args[-1] = args[-1].replace("python3 ~/.tmux/vtabs.py", "touch " + self.tmp + "/ensure-called #")
        result = subprocess.run(
            ["tmux", "-S", self.sock, *args], capture_output=True, text=True,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        real = next(p[0] for p in self.panes() if p[1] == "main")
        self.tmux("resize-pane", "-t", real, "-x", "70")
        time.sleep(0.3)
        self.assertFalse(Path(self.tmp, "ensure-called").exists())

    def test_sidebar_guard_sees_inactive_panes(self):
        self.vtabs("toggle")
        # The real pane remains active, but P: iterates over every pane.
        self.assertEqual(self.panes()[1][2], "1")
        self.assertEqual(self.tmux("display", "-p", "-t", "main:1", vtabs.HAS_SIDEBAR), "1")

    def test_signal_before_waiter_is_retained(self):
        self.tmux("wait-for", "-S", "early-notification")
        result = subprocess.run(
            ["tmux", "-S", self.sock, "wait-for", "early-notification"],
            timeout=3, capture_output=True,
        )
        self.assertEqual(result.returncode, 0)

    def test_selecting_a_window_wakes_its_sidebar(self):
        # Test the hook without a renderer competing for the same one-shot
        # channel notification.
        self.tmux("set", "-g", "@vtabs-suspended", "1")
        self.tmux("set", "-g", "@vtabs-enabled", "on")
        wid = self.tmux("display", "-p", "-t", "main:2", "#{window_id}")
        waiter = subprocess.Popen(["tmux", "-S", self.sock, "wait-for", f"vtabs-{wid}"])
        self.addCleanup(waiter.kill)
        time.sleep(0.3)
        result = subprocess.run(
            ["tmux", "-S", self.sock, "select-window", "-t", "main:2"],
            capture_output=True,
            text=True,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(waiter.wait(timeout=3), 0)

    def test_drag_end_adopts_width_everywhere_and_remembers_it(self):
        self.vtabs("toggle")
        self.wait_for(lambda: self.panes("main:2")[0][1] == "side")
        wid = self.tmux("display", "-p", "-t", "main:1", "#{window_id}")
        self.tmux("resize-pane", "-t", self.sidebar(), "-x", "44")
        self.vtabs("adopt", wid)
        self.assertEqual([self.panes(w)[0][3] for w in ("main:1", "main:2")], ["44", "44"])
        self.assertEqual(Path(self.tmp, "tmux", "vtabs-width").read_text(), "44\n")
        # A new server (option unset) starts sidebars at the remembered width.
        self.tmux("set-option", "-gu", "@vtabs-width")
        self.tmux("new-window", "-t", "main", "sleep 600")
        self.wait_for(lambda: self.panes("main:3")[0][1:] == ["side", "0", "44"])

    def test_latest_marks_its_target_seen(self):
        now = int(time.time())
        mains = {}
        for window, since in (("main:1", now - 100), ("main:2", now - 50)):
            mains[window] = self.panes(window)[-1][0]
            self.tmux("set-option", "-p", "-t", mains[window], "@agent-state", "done")
            self.tmux("set-option", "-p", "-t", mains[window], "@agent-state-since", str(since))
        seen = lambda w: self.tmux("display", "-p", "-t", mains[w], "#{@agent-seen}")  # noqa: E731
        self.vtabs("latest")  # no client to switch, but the jump counts as seen
        self.assertEqual((seen("main:1"), seen("main:2")), ("", str(now - 50)))
        self.vtabs("latest")  # so the next press moves on
        self.assertEqual(seen("main:1"), str(now - 100))
        self.vtabs("latest")  # nothing left

    def test_find_switches_to_the_pane_that_touched_a_ref(self):
        self.attach()
        now = int(time.time())
        # A pane running "claude" (the harness that writes @agent-refs).
        claude = Path(self.tmp, "claude")
        # A copy of bash (a symlink keeps the old name on macOS; coreutils may
        # be one multi-call binary that dispatches on its name), waiting in a
        # builtin so no child takes the foreground.
        shutil.copy(shutil.which("bash"), claude)
        target = self.tmux("split-window", "-P", "-F", "#{pane_id}", "-t", "main:2", "-c", self.tmp,
                           f"exec {claude} -c 'read -t 600'")
        self.wait_for(lambda: self.tmux("display", "-p", "-t", target, "#{pane_current_command}") == "claude")
        self.tmux("select-pane", "-t", self.panes("main:2")[-2][0])
        for name, value in (("@agent-state", "done"), ("@agent-refs", f"o/app#12:a:{now} o/r#3:v:{now}")):
            self.tmux("set-option", "-p", "-t", target, name, value)
        run = lambda *a: subprocess.run([sys.executable, str(SCRIPT), self.sock, "find", *a],  # noqa: E731
                                        capture_output=True, text=True, timeout=20)
        listed = run("app#12", "--list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("main:2", listed.stdout)
        self.assertEqual(self.tmux("display", "-p", "#{window_index}"), "1")  # --list does not move
        done = run("https://github.com/o/app/pull/12")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.tmux("display", "-p", "#{window_index} #{pane_id}"), f"2 {target}")
        self.assertEqual(run("o/app#13").returncode, 1)
        # A wrapper-started agent (tmux reports the shell; no sidebar scan ran):
        # find scans processes itself.
        wrapped = self.tmux("split-window", "-P", "-F", "#{pane_id}", "-d", "-t", "main:1", "-c", self.tmp,
                            f"sh -c '{claude} -c \"read -t 600\"; true'")  # `; true`: sh stays the parent
        # tmux names the shell (macOS's sh is bash), not the agent under it.
        self.wait_for(lambda: self.tmux("display", "-p", "-t", wrapped, "#{pane_current_command}") in vtabs.SHELLS)
        for name, value in (("@agent-state", "working"), ("@agent-refs", f"o/wrap#5:a:{now}")):
            self.tmux("set-option", "-p", "-t", wrapped, name, value)
        listed = run("wrap#5", "--list")
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        # No client to switch: says so and fails, so Raycast does not claim a jump.
        self.tmux("detach-client", "-a")
        for client in self.tmux("list-clients", "-F", "#{client_name}").splitlines():
            self.tmux("detach-client", "-t", client)
        self.wait_for(lambda: not self.tmux("list-clients"))
        failed = run("o/app#12")
        self.assertEqual(failed.returncode, 3, failed.stdout)
        self.assertIn("could not switch", failed.stdout)
        self.assertEqual(run("not a ref").returncode, 2)

    def test_conf_hooks_and_binding_parse(self):
        hooks = self.tmux("show-hooks", "-g").splitlines()
        for hook in ("session-window-changed", "client-focus-in", "client-session-changed"):
            # show-hooks lists every hook name, set or not: check the command.
            self.assertTrue(any(h.startswith(hook) and " seen" in h for h in hooks), hook)
        binding = self.tmux("list-keys", "-T", "root", "MouseDragEnd1Border")
        self.assertIn("adopt #{window_id} #{mouse_x}", binding)

    def test_s_shows_the_recent_order_in_every_sidebar(self):
        self.vtabs("toggle")
        self.wait_for(lambda: len(self.panes("main:2")) == 2)
        now = int(time.time())
        for index, ago in (("1", 5000), ("2", 20)):
            real = next(p[0] for p in self.panes(f"main:{index}") if p[1] == "main")
            self.tmux("set", "-p", "-t", real, "@agent-state-since", str(now - ago))
            self.tmux("set", "-p", "-t", real, "@agent-state", "idle")

        def shown(target):
            return self.tmux("capture-pane", "-p", "-t", self.sidebar(target)).splitlines()

        self.wait_for(lambda: shown("main:1") and "main" in shown("main:1")[0])
        self.tmux("send-keys", "-t", self.sidebar(), "s")
        for target in ("main:1", "main:2"):
            self.wait_for(lambda t=target: [line.split()[0] for line in shown(t) if line.strip()][:1] == ["active"])
            rows = [line for line in shown(target) if line.strip()]
            self.assertRegex(rows[1], r"^.2 ")
            self.assertRegex(rows[2], r"^ earlier ")
            self.assertRegex(rows[3], r"^.1 ")
        self.assertEqual(Path(self.tmp, "tmux", "vtabs-sort").read_text(), "recent\n")
        self.tmux("send-keys", "-t", self.sidebar(), "s")
        self.wait_for(lambda: "main" in shown("main:1")[0])

    def test_adopt_ignores_other_borders(self):
        self.vtabs("toggle")
        wid = self.tmux("display", "-p", "-t", "main:1", "#{window_id}")
        self.tmux("resize-pane", "-t", self.sidebar(), "-x", "44")
        self.vtabs("adopt", wid, "90")  # drag ended far from the sidebar edge
        self.assertEqual(self.panes("main:2")[0][3], "32")
        self.vtabs("adopt", wid, "44")  # on its edge (pane_right + 1)
        self.assertEqual(self.panes("main:2")[0][3], "44")

    def attach(self):
        """Attach a client through a pty; returns a send(bytes) function."""
        pid, fd = pty.fork()
        if pid == 0:
            os.environ.pop("TMUX", None)
            os.environ.pop("TMUX_PANE", None)
            os.environ["TERM"] = "xterm-256color"
            os.execvp("tmux", ["tmux", "-S", self.sock, "attach", "-t", "main"])
        # Cleanups run last-first: kill, close, reap. On macOS a killed
        # client blocks in exit until its pty output drains, so the master
        # must be closed before waitpid or the suite hangs for good.
        self.addCleanup(os.waitpid, pid, 0)
        self.addCleanup(os.close, fd)
        self.addCleanup(os.kill, pid, 9)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))

        def drain(seconds):
            end = time.time() + seconds
            while time.time() < end:
                if select.select([fd], [], [], 0.05)[0]:
                    try:
                        os.read(fd, 65536)
                    except OSError:
                        return

        def send(data):
            os.write(fd, data)
            drain(0.2)

        drain(1.5)
        return send

    def where(self):
        return self.tmux("display", "-p", "#I #{?@vtabs,side,main}")

    def test_keyboard_navigation(self):
        self.tmux("new-window", "-t", "main", "sleep 600")
        self.tmux("select-window", "-t", "main:1")
        self.vtabs("toggle")
        send = self.attach()
        send(b"\x02\t")  # prefix+Tab focuses the sidebar
        self.wait_for(lambda: self.where() == "1 side")
        send(b"\x1b[B")  # down: next window, focus stays in its sidebar
        self.wait_for(lambda: self.where() == "2 side")
        self.wait_for(lambda: "\u258c2" in self.tmux("capture-pane", "-p", "-t", self.sidebar("main:2")))
        send(b"j")
        self.wait_for(lambda: self.where() == "3 side")
        send(b"k")
        self.wait_for(lambda: self.where() == "2 side")
        send(b"\r")  # Enter: back to the window's own pane
        self.wait_for(lambda: self.where() == "2 main")
        send(b"\x02\t")
        self.wait_for(lambda: self.where() == "2 side")
        send(b"3")  # digit: jump to that window
        self.wait_for(lambda: self.where() == "3 side")
        send(b"\x1b")
        self.wait_for(lambda: self.where() == "3 main")
        # prefix+Tab from the sidebar itself hides the sidebars.
        send(b"\x02\t")
        self.wait_for(lambda: self.where() == "3 side")
        send(b"\x02\t")
        self.wait_for(lambda: self.tmux("show", "-gv", "@vtabs-enabled") == "off")
        self.wait_for(lambda: [p[1] for p in self.panes("main:3")] == ["main"])
        self.assertEqual(self.where(), "3 main")
        # ...and prefix+Tab brings them back, focused.
        send(b"\x02\t")
        self.wait_for(lambda: self.where() == "3 side")

    def test_mouse_drag_of_sidebar_edge_resizes_all(self):
        self.vtabs("toggle")
        send = self.attach()
        # The sidebar is columns 0-31; its border is column 32 (SGR x=33).
        send(b"\x1b[<0;33;10M")
        send(b"\x1b[<32;38;10M")
        send(b"\x1b[<32;41;10M")
        send(b"\x1b[<0;41;10m")
        self.wait_for(lambda: self.panes("main:2")[0][3] == "40")
        self.assertEqual(self.tmux("show", "-gv", "@vtabs-width"), "40")

    def test_fragmented_navigation_keeps_input_in_receiving_process(self):
        self.tmux("new-window", "-t", "main", "sleep 600")
        self.tmux("select-window", "-t", "main:1")
        self.vtabs("toggle")
        send = self.attach()
        send(b"\x02\t")
        self.wait_for(lambda: self.where() == "1 side")
        source = self.sidebar()
        # Inject at the pane-stdin boundary: the terminal-facing tmux parser
        # normally assembles CSI keys before forwarding them. Route the next
        # fragment to whichever pane is active, not to the original Sidebar.
        self.tmux("send-keys", "-H", "-t", source, "6a", "1b", "5b")
        time.sleep(0.3)
        active = self.tmux("display", "-p", "#{pane_id}")
        self.tmux("send-keys", "-H", "-t", active, "42")
        self.wait_for(lambda: self.where() == "3 side")
        self.assertEqual(active, source)

    def test_navigation_and_back_in_one_read(self):
        self.vtabs("toggle")
        send = self.attach()
        for suffix in (b"\r", b"\x1b"):
            self.tmux("select-window", "-t", "main:1")
            real = next(p[0] for p in self.panes() if p[1] == "main")
            self.tmux("select-pane", "-t", real)
            send(b"\x02\t")
            self.wait_for(lambda: self.where() == "1 side")
            # Wait until the sidebar has painted the focused state and settled in select().
            self.wait_for(
                lambda: "↑↓ switch" in self.tmux("capture-pane", "-p", "-t", self.sidebar("main:1"))
            )
            send(b"j" + suffix)
            self.wait_for(lambda: self.where() == "2 main")

    def test_mouse_click_switches_window_and_leaves_no_focus_behind(self):
        self.tmux("set", "-g", "pane-border-status", "top")
        self.vtabs("toggle")
        send = self.attach()
        # Row 1 is the pane border; sidebar line 2 (terminal row 4) is window 2.
        send(b"\x1b[<0;5;4M\x1b[<0;5;4m")
        self.wait_for(lambda: self.where() == "2 main")
        # Window 1 keeps focus on its own pane, not the clicked sidebar.
        active = self.tmux("display", "-p", "-t", "main:1", "#{?@vtabs,side,main}")
        self.assertEqual(active, "main")

    def test_hub_restart_reconnects_panes_without_dropping_sidebars(self):
        self.vtabs("toggle")
        side = self.sidebar()
        self.wait_for(lambda: "▾ main" in self.tmux("capture-pane", "-p", "-t", side))
        # Kill the hub socket/process; sidebars must stay open and respawn it.
        ps_out = subprocess.check_output(["ps", "-Ao", "pid,command"], text=True)
        hub_pids = [
            int(line.split()[0])
            for line in ps_out.splitlines()
            if self.sock in line and " hub" in line and "vtabs.py" in line
        ]
        self.assertEqual(len(hub_pids), 1, hub_pids)
        os.kill(hub_pids[0], signal.SIGKILL)
        self.tmux("new-window", "-t", "main", "sleep 600")
        self.wait_for(lambda: "3 " in self.tmux("capture-pane", "-p", "-t", side), timeout=8)
        self.assertEqual(self.sidebar("main:1"), side)  # same sidebar pane survived


class RestoredTests(ServerCase):
    def test_dead_sidebars_from_a_resurrect_restore_are_restarted_in_place(self):
        # As after a restore: pane 0 is a shell with the sidebar's old title.
        self.tmux("set", "-g", "pane-base-index", "0")
        self.tmux("split-window", "-fhbd", "-l", "30", "-t", "main:1", "sh")
        dead, agent = (p[0] for p in self.panes("main:1"))
        self.tmux("select-pane", "-t", dead, "-T", "vtabs")
        # The user's own shell at the same place in a window without a sidebar.
        self.tmux("split-window", "-fhbd", "-l", "30", "-t", "main:2", "sh")
        own = self.panes("main:2")[0][0]
        self.tmux("select-pane", "-t", own, "-T", "vtabs")
        rdir = Path(self.tmp, "resurrect")
        rdir.mkdir()
        rows = [
            ["pane", "main", "1", "1", ":*", "0", "vtabs", ":/", "0", "vtabs-pane-b3ff", ":"],
            ["pane", "main", "1", "1", ":*", "1", "agent", ":/", "1", "sleep", ":sleep 600"],
            ["pane", "main", "2", "0", ":", "0", "vtabs", ":/", "0", "sh", ":"],  # only its title says so
        ]
        Path(rdir, "last").write_text("".join("\t".join(r) + "\n" for r in rows))
        self.tmux("set", "-g", "@resurrect-dir", str(rdir))
        self.vtabs("restored")
        self.wait_for(lambda: [p[:2] for p in self.panes("main:1")] == [[dead, "side"], [agent, "main"]])
        self.assertEqual(self.tmux("show", "-gqv", "@vtabs-enabled"), "on")
        self.assertEqual(self.tmux("show", "-gqv", "@vtabs-suspended"), "")
        # The other window gets a sidebar of its own; the shell is untouched.
        self.wait_for(lambda: [p[1] for p in self.panes("main:2")] == ["side", "main", "main"])
        self.assertEqual(self.panes("main:2")[1][0], own)

    def test_sidebars_stay_hidden_if_the_save_had_none(self):
        self.tmux("set", "-g", "@resurrect-dir", self.tmp)
        self.vtabs("restored")
        self.assertEqual(self.tmux("show", "-gqv", "@vtabs-enabled"), "")
        self.assertEqual([p[1] for p in self.panes("main:1")], ["main"])

    def test_enabled_sidebars_come_up_even_if_the_save_had_none(self):
        self.tmux("set", "-g", "@resurrect-dir", self.tmp)
        self.tmux("set", "-g", "@vtabs-enabled", "on")
        self.tmux("set", "-g", "@vtabs-suspended", "1")  # as the pre-restore hook does
        self.vtabs("restored")
        self.wait_for(lambda: [p[1] for p in self.panes("main:1")] == ["side", "main"])


class NoShimServerTests(ServerCase):
    # Set before the server starts: vtabs.conf runs `ensure` in the background
    # at startup, which would otherwise compile the shim if it got to run late.
    extra_env = {"VTABS_NO_SHIM": "1"}

    def test_python_fallback_client_without_c_shim(self):
        self.vtabs("toggle")
        side = self.sidebar()
        self.wait_for(lambda: "▾ main" in self.tmux("capture-pane", "-p", "-t", side))
        # Load-bearing check: neither ensure() nor render() compiled the C shim.
        self.assertEqual(list(Path(self.tmp, "tmux-vtabs").glob("vtabs-pane-*")), [])
        self.assertIn(" render", self.tmux("display", "-p", "-t", side, "#{pane_start_command}"))
        self.vtabs("toggle")
        self.wait_for(lambda: [p[1] for p in self.panes()] == ["main"])


class StabilityAndPerfTests(unittest.TestCase):
    def test_parse_remote_children_walks_ancestors_for_ssh_mosh_autossh(self):
        ps_text = "\n".join([
            "  100     1 -fish",
            "  101   100 ssh erb-main3 -t tmux a -t goldfish",
            "  200     1 -fish",
            "  201   200 /opt/homebrew/bin/mosh-client -# erb-main3 -- tmux a -t ops | 10.0.0.3 60001",
            "  300     1 -fish",
            "  301   300 autossh -M 0 bob",
            "  302   301 ssh -N -T bob",
            "  400     1 ssh -p 2222 direct@host tmux new -A -s dev",
            # ProxyCommand child with lower PID (PID wrap) must lose to shallower outer ssh.
            "   50   501 ssh -W [target]:22 bastion",
            "  500     1 -fish",
            "  501   500 ssh -J bastion target",
        ])
        panes = [
            pane(pane_id="%1", pane_pid="100", pane_current_command="ssh"),
            pane(pane_id="%2", pane_pid="200", pane_current_command="mosh-client"),
            pane(pane_id="%3", pane_pid="300", pane_current_command="autossh"),
            pane(pane_id="%4", pane_pid="400", pane_current_command="ssh"),
            pane(pane_id="%5", pane_pid="500", pane_current_command="ssh"),
        ]
        got = vtabs.parse_remote_children(ps_text, panes)
        self.assertEqual(got["100"], {"host": "erb-main3", "conn": ("--", "erb-main3"), "argv_session": "goldfish"})
        self.assertEqual(got["200"], {"host": "erb-main3", "conn": ("--", "erb-main3"), "argv_session": "ops"})
        self.assertEqual(got["300"], {"host": "bob", "conn": ("--", "bob"), "argv_session": None})
        self.assertEqual(got["400"], {"host": "host", "conn": ("-p", "2222", "--", "direct@host"), "argv_session": "dev"})
        self.assertEqual(got["500"], {"host": "target", "conn": ("-J", "bastion", "--", "target"), "argv_session": None})

    def test_mosh_label_strips_prefix_before_unwrapping(self):
        self.assertEqual(
            vtabs.pane_label(pane(pane_current_command="mosh-client", pane_title="[mosh] [work:1] ✳ Fix bug (/proj)")),
            "Fix bug",
        )

    def test_pick_session_disambiguates_duplicate_window_names_and_sizes(self):
        rp = [
            remote_pane(session_name="bob-operator", window_id="@8", window_name="claude:erbot"),
            remote_pane(session_name="fleet-scout", window_id="@12", window_name="claude:erbot", pane_id="%2"),
        ]
        clients = [
            {"session": "bob-operator", "size": "236x81", "activity": 100},
            {"session": "fleet-scout", "size": "236x81", "activity": 200},
        ]
        probe = lambda pid, t, cands: vtabs.match_status_line(  # noqa: E731
            ["❯ ", " bob-operator   1  claude:erbot +   erb-main3"], cands
        )
        # Status bar wins when available.
        self.assertEqual(
            vtabs.pick_session(
                "[mosh] claude:erbot @ erb-main3", rp, clients, "236x81",
                argv_session="fleet-scout", status_probe=probe, pane_id="%9",
            ),
            "bob-operator",
        )
        # Default numeric tmux status bar: `[0] 0:claude* 1:zsh` matches only "0",
        # never mid-line window index `1:`.
        self.assertEqual(vtabs.match_status_line(["❯ ", "[0] 0:claude* 1:zsh"], {"0", "1"}), "0")
        self.assertIsNone(vtabs.match_status_line(["❯ ", "[0] 0:claude* 1:zsh"], {"1"}))
        # Without status bar, argv_session breaks the tie.
        self.assertEqual(
            vtabs.pick_session(
                "[mosh] claude:erbot @ erb-main3", rp, clients, "236x81", argv_session="bob-operator"
            ),
            "bob-operator",
        )
        # Without argv_session, claimed sessions from sibling panes break the tie.
        self.assertEqual(
            vtabs.pick_session(
                "[mosh] claude:erbot @ erb-main3", rp, clients, "236x81", claimed={"fleet-scout"}
            ),
            "bob-operator",
        )
        # Sibling claim must not override an already-resolved previous session
        # (multiple local panes can legitimately attach to the same remote session).
        self.assertEqual(
            vtabs.pick_session(
                "[mosh] claude:erbot @ erb-main3", rp, clients, "236x81",
                previous="fleet-scout", claimed={"fleet-scout"},
            ),
            "fleet-scout",
        )
        # Early label before the first remote poll completes.
        self.assertEqual(
            vtabs.pick_session("goldfish-plan @ erb-main3", None, [], "236x81", argv_session="goldfish"),
            "goldfish",
        )
        # A plain ssh shell (`user@box: ~`) at the same WxH as a sibling pane
        # must NOT steal a session whose remote client is already claimed.
        one_work = [{"session": "work", "size": "87x30", "activity": 100}]
        work_and_ops = [
            {"session": "work", "size": "87x30", "activity": 100},
            {"session": "ops", "size": "80x24", "activity": 200},
        ]
        rp_two = [
            remote_pane(session_name="work", window_id="@1", window_name="plan"),
            remote_pane(session_name="ops", window_id="@2", window_name="notes", pane_id="%2"),
        ]
        self.assertIsNone(
            vtabs.pick_session("user@box: ~", rp_two, one_work, "87x30", claimed={"work": 1})
        )
        self.assertIsNone(
            vtabs.pick_session("user@box: ~", rp_two, work_and_ops, "87x30", claimed={"work": 1})
        )
        # Phone-plus-window case: work has 229x81 (claimed) + 80x24 (phone), plus
        # another session ops; a plain shell at 229x81 must still return None.
        work_phone_and_ops = [
            {"session": "work", "size": "229x81", "activity": 100},
            {"session": "work", "size": "80x24", "activity": 110},
            {"session": "ops", "size": "229x81", "activity": 200},
        ]
        self.assertIsNone(
            vtabs.pick_session(
                "user@box: ~", rp_two, work_phone_and_ops, "229x81",
                previous="work", claimed={"work": 1},
            )
        )
        # The same for a shell titled like a nested tmux ("btop @ box", which
        # fish_title sets over ssh), also if it was tagged with work before,
        # and when work is the only session attached.
        for clients, claims in (
            (work_phone_and_ops, {"work": 1, "ops": 1}),
            (work_phone_and_ops[:2], {"work": 1}),
        ):
            for title in ("btop @ box", "~ @ box", "user@box: ~"):
                self.assertIsNone(
                    vtabs.pick_session(
                        title, rp_two, clients, "229x81",
                        previous="work", previous_verified=True, claimed=claims,
                    ),
                    title,
                )
        # A sibling at the phone's size leaves the 229x81 client to this pane.
        self.assertEqual(
            vtabs.pick_session(
                "~ @ box", rp_two, work_phone_and_ops[:2], "229x81",
                claimed={"work": 1}, claimed_here={"work": 0},
            ),
            "work",
        )
        # If work actually has TWO attached clients at 87x30, a second pane can claim it.
        two_work = one_work + [{"session": "work", "size": "87x30", "activity": 150}]
        self.assertEqual(
            vtabs.pick_session("user@box: ~", rp_two, two_work, "87x30", claimed={"work": 1}),
            "work",
        )
        # Linked local window: same pane_id listed in two sessions counts as ONE claim.
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        conn = ("--", "box")
        ckey = vtabs.conn_key("box", conn)
        tsv = [vtabs.SEP.join(p.get(f, "") for f in vtabs.FIELDS) for p in rp_two]
        tsv += [vtabs.SEP.join(["client", c["session"], *c["size"].split("x"), str(c["activity"])])
                for c in two_work]  # fmt: skip
        p1_a = pane(session_id="$0", window_id="@1", pane_id="%1", pane_pid="10",
                    pane_current_command="ssh", pane_width="87", pane_height="30",
                    pane_title="plan @ box")  # fmt: skip
        p1_b = dict(p1_a, session_id="$1", session_name="other")  # linked window
        p2 = pane(session_id="$0", window_id="@2", window_index="2", pane_id="%2", pane_pid="20",
                  pane_current_command="ssh", pane_width="87", pane_height="30",
                  pane_title="user@box: ~")  # fmt: skip
        with patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}), \
                patch.object(vtabs, "tmux", return_value=subprocess.CompletedProcess([], 0, "", "")):
            cache = vtabs.cache_dir()
            cache.mkdir(parents=True)
            (cache / f"remote-{ckey}.tsv").write_text("\n".join(tsv) + "\n")
            rem = vtabs.Remotes()
            rem.hosts = {"10": ("box", conn), "20": ("box", conn)}
            view = rem.view([p1_a, p1_b, p2], time.time())
        self.assertEqual(view[key(p1_a)]["session"], "work")
        self.assertEqual(view[key(p1_b)]["session"], "work")
        self.assertEqual(view[key(p2)]["session"], "work")

    def test_spinner_ticks_do_not_trigger_rediscovery(self):
        calls = []
        fake = lambda panes: calls.append(1) or {"10": ("box", ("--", "box"))}  # noqa: E731
        with patch.object(vtabs, "ssh_children", fake):
            r = vtabs.Remotes()
            r.discover([pane(pane_pid="10", pane_current_command="ssh", pane_title="⠂ Working")])
            r.discover([pane(pane_pid="10", pane_current_command="ssh", pane_title="⠐ Working")])
            r.discover([pane(pane_pid="10", pane_current_command="ssh", pane_title="⠠ Working")])
            self.assertEqual(len(calls), 1)
            # Wrapped remote titles with mid-string spinners also do not re-trigger ps.
            r.discover([pane(pane_pid="10", pane_current_command="ssh", pane_title="[work:1] ⠂ Task (/p)")])
            self.assertEqual(len(calls), 2)
            r.discover([pane(pane_pid="10", pane_current_command="ssh", pane_title="[work:1] ⠐ Task (/p)")])
            r.discover([pane(pane_pid="10", pane_current_command="ssh", pane_title="[work:1] ⠠ Task (/p)")])
            self.assertEqual(len(calls), 2)
            r.discover([pane(pane_pid="10", pane_current_command="ssh", pane_title="[other:1] New")])
            self.assertEqual(len(calls), 3)

    def test_remotes_collect_cleanup_and_shared_mtime_guard(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}):
            cache = vtabs.cache_dir()
            cache.mkdir(parents=True)
            part_hung = cache / "remote-h-2.124.part"
            part_hung.write_text("partial")
            hung = unittest.mock.Mock(**{"poll.return_value": None})
            r = vtabs.Remotes()
            r.running = {"h-2": (hung, part_hung)}
            r.last = {"h-2": time.monotonic() - 25}
            r.collect()
            hung.kill.assert_called_once()
            hung.wait.assert_called_once()
            self.assertFalse(part_hung.exists())
            # Shared fresh cache published by another sidebar skips duplicate poll.
            conn = ("--", "box")
            ckey = vtabs.conn_key("box", conn)
            dest = cache / f"remote-{ckey}.tsv"
            dest.write_text("fresh\n")
            r.hosts = {"10": ("box", conn)}
            with patch.object(vtabs.subprocess, "Popen") as popen:
                r.poll()
                popen.assert_not_called()
            # Own slow poll (finished >0.5s after start) must NOT double the interval.
            r.own_mtime[ckey] = dest.stat().st_mtime
            r.last[ckey] = time.monotonic() - vtabs.REMOTE_EVERY - 0.1
            with patch.object(vtabs.subprocess, "Popen") as popen:
                r.poll()
                popen.assert_called_once()
            r.cleanup()
            # Same for Procs: own slow scan does not double PROC_EVERY.
            scan = vtabs.Procs()
            ppath = scan.path()
            ppath.write_text("{}")
            with patch.object(vtabs.subprocess, "Popen") as popen:
                scan.maybe_run()
                popen.assert_not_called()  # fresh file from another sidebar
            scan.own_mtime = ppath.stat().st_mtime
            scan.started = time.monotonic() - vtabs.PROC_EVERY - 0.1
            with patch.object(vtabs.subprocess, "Popen") as popen:
                scan.maybe_run()
                popen.assert_called_once()

    def test_batched_options_use_one_tmux_call(self):
        calls = []
        values = vtabs.SEP.join(("my-widget", "15", "900", "120", "work main", "recent", "72", "12345", "on", ""))

        def fake(*args, check=False):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, values + "\n", "")

        with patch.object(vtabs, "SOCKET", "/tmp/test-opt-sock"), \
                patch.object(vtabs, "tmux", fake), \
                patch.object(vtabs, "_opt_cache", {}), \
                patch.object(vtabs, "_opt_meta", ("", 0.0)):
            vtabs.refresh_options(force=True)
            self.assertEqual(len(calls), 1)
            self.assertEqual(vtabs.cached_option("@vtabs-widget"), "my-widget")
            self.assertEqual(vtabs.cached_option("@vtabs-widget-interval"), "15")
            self.assertEqual(vtabs.cached_option("@vtabs-waiting-max"), "900")
            self.assertEqual(vtabs.cached_option("@vtabs-recent"), "120")
            self.assertEqual(vtabs.recent_fresh(), 120)
            self.assertEqual(vtabs.cached_option("@vtabs-session-order"), "work main")
            self.assertEqual(vtabs.sort_mode(), "recent")
            self.assertEqual(vtabs.cached_option("@cc-7d"), "72")
            self.assertEqual(vtabs.cached_option("@cc-7d-reset"), "12345")
            self.assertEqual(vtabs.cached_option("@vtabs-enabled"), "on")
            self.assertEqual(vtabs.cached_option("@vtabs-suspended"), "")
            vtabs.refresh_options()
            self.assertEqual(len(calls), 1)

    def test_shim_start_command_recognized_as_sidebar(self):
        shim = "exec /tmp/vtabs-pane-0123456789 /h/.tmux/vtabs.py /s /tmp/hub.sock /tmp/exits.log /usr/bin/python3"
        self.assertTrue(vtabs.is_sidebar(pane(pane_start_command=shim)))
        self.assertTrue(vtabs.is_sidebar(pane(pane_start_command=f'"{shim}"')))
        self.assertFalse(vtabs.is_sidebar(pane(pane_start_command="vim vtabs-pane-1234")))

    def test_mark_seen_skips_list_clients_when_only_hidden_windows_unseen(self):
        hidden_done = pane(
            window_id="@2", window_active="0", session_attached="1",
            pane_id="%2", state="done", since="100",
        )
        with patch.object(vtabs, "tmux") as m:
            vtabs.mark_seen([hidden_done])
            m.assert_not_called()

    def test_shown_signature_ignores_unshown_remote_session_age_ticks(self):
        local = [pane(window_id="@1", pane_id="%1", pane_current_command="ssh")]
        remotes = {
            "$0:@1": {
                "host": "box", "conn": ("--", "box"), "session": "shown", "failed": False,
                "panes": [
                    remote_pane(session_name="shown", window_id="@1", pane_id="%1",
                                state="working", since="100"),
                    remote_pane(session_name="other", window_id="@2", pane_id="%2",
                                state="working", since="950"),
                ],
            }
        }
        # At now=1000 "other" is "now" (50s); at now=1020 "other" is "1m" (70s),
        # while "shown" stays "15m". Unshown sessions only display rolled-up state.
        self.assertEqual(
            vtabs.shown_signature(local, remotes, [], {}, now=1000),
            vtabs.shown_signature(local, remotes, [], {}, now=1020),
        )

    def test_shown_signature_changes_when_remote_active_pane_changes(self):
        local = [pane(window_id="@1", pane_id="%1", pane_current_command="ssh")]
        def make_remotes(first_active):
            return {
                "$0:@1": {
                    "host": "box", "conn": ("--", "box"), "session": "shown", "failed": False,
                    "panes": [
                        remote_pane(session_name="shown", window_id="@1", pane_id="%1",
                                    pane_current_command="vim", pane_title="first",
                                    pane_active="1" if first_active else "0"),
                        remote_pane(session_name="shown", window_id="@1", pane_id="%2",
                                    pane_current_command="vim", pane_title="second",
                                    pane_active="0" if first_active else "1"),
                    ],
                }
            }
        self.assertNotEqual(
            vtabs.shown_signature(local, make_remotes(True), [], {}, now=1000),
            vtabs.shown_signature(local, make_remotes(False), [], {}, now=1000),
        )

    def test_render_pass_draws_the_same_frames_and_hands_out_copies(self):
        # Three sessions of four windows, each with a sidebar; too tall for 12
        # rows, so other sessions fold. One ssh window shows a remote session.
        panes = []
        for s in range(3):
            for w in range(4):
                wid, sid = f"@{s * 10 + w}", f"${s}"
                common = dict(session_id=sid, session_name=f"s{s}", window_id=wid,
                              window_index=str(w + 1), window_active="1" if w == 0 else "0")
                panes.append(pane(pane_id=f"%{s}{w}0", sidebar=True, **common))
                panes.append(pane(pane_id=f"%{s}{w}1", pane_title=f"✳ task {s}{w}",
                                  pane_current_command="ssh" if (s, w) == (0, 1) else "claude",
                                  state="done" if w == 2 else "working", since="900", **common))
        remotes = {
            "$0:@1": {"host": "box", "conn": ("--", "box"), "session": "work", "panes": [
                remote_pane(session_name="work", window_id="@5", pane_title="✳ Remote", state="done", since="1"),
                remote_pane(session_name="ops", window_id="@6", pane_id="%6", pane_pid="6"),
            ]},
        }  # fmt: skip

        def frames():
            return [
                vtabs.paint(vtabs.build(panes, me, 40, 12, False, 1000, remotes, None, None, hidden=hidden), 40, False)
                for me in panes if me["sidebar"] for hidden in (False, True)
            ]

        plain = frames()
        with vtabs.render_pass():
            shared = frames()
            first = vtabs.window_info(panes[:2])
            first["label"] = "changed by a caller"
            self.assertNotEqual(vtabs.window_info(panes[:2])["label"], "changed by a caller")
        self.assertEqual(shared, plain)
        self.assertIn("▸", "".join(plain))  # the case that lays out twice
        self.assertIsNone(vtabs._PASS_MEMO)

    def test_toggle_off_dedups_linked_windows_and_batch_isolates_failures(self):
        calls = []

        def fake(*args, check=False):
            calls.append(args)
            if args == ("show-options", "-gqv", "@vtabs-enabled"):
                return subprocess.CompletedProcess(args, 0, "on\n", "")
            # Simulate a mid-flight missing pane failing the combined batch.
            if ";" in args and "%missing" in args:
                return subprocess.CompletedProcess(args, 1, "", "can't find pane: %missing")
            return subprocess.CompletedProcess(args, 0, "", "")

        # Linked window: %2 appears twice in snapshot() across two sessions.
        panes = [
            pane(session_id="$0", window_id="@1", pane_id="%2", sidebar=True),
            pane(session_id="$1", window_id="@1", pane_id="%2", sidebar=True),
            pane(session_id="$0", window_id="@2", pane_id="%missing", sidebar=True),
            pane(session_id="$0", window_id="@3", pane_id="%4", sidebar=True),
        ]
        with patch.object(vtabs, "tmux", fake), \
                patch.object(vtabs, "snapshot", return_value=panes), \
                patch.object(vtabs, "wake_hub", return_value=True):
            vtabs.toggle()
        # Combined batch had %2 once (not twice), failed on %missing, then replayed individually.
        batch = [c for c in calls if ";" in c]
        self.assertEqual(len(batch), 1)
        self.assertEqual(batch[0].count("%2"), 1)
        singles = [c for c in calls if c[:2] == ("kill-pane", "-t") and ";" not in c]
        self.assertEqual(singles, [("kill-pane", "-t", "%2"), ("kill-pane", "-t", "%missing"), ("kill-pane", "-t", "%4")])

    def test_hub_procs_keeps_ps_results_when_lsof_missing(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        r_fd, w_fd = os.pipe()
        self.addCleanup(os.close, r_fd)
        self.addCleanup(os.close, w_fd)

        class FakeProc:
            def __init__(self, out):
                self._out = out
                self.waited = False

            def communicate(self, timeout=None):
                self.waited = True
                return self._out, ""

        ps_proc = FakeProc("  100     1 S    fish\n  101   100 T    vim\n")

        def fake_popen(argv, **kw):
            if argv[0] == "lsof":
                raise FileNotFoundError("lsof")
            return ps_proc

        with patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}), \
                patch.object(vtabs, "SOCKET", "/tmp/test-hubprocs"), \
                patch.object(vtabs.subprocess, "Popen", fake_popen):
            hp = vtabs.HubProcs(w_fd)
            hp._scan({"100": "%1"})
            data, mtime = hp.view(time.time())
        self.assertTrue(ps_proc.waited)
        self.assertGreater(mtime, 0)
        self.assertEqual(data, {"%1": {"ports": [], "stopped": ["vim"]}})

    def test_hub_client_coalesces_pending_frames_without_truncating_in_flight(self):
        sent_chunks = []

        class SlowSock:
            def __init__(self):
                self.allow = 0

            def fileno(self):
                return 99

            def send(self, buf):
                if self.allow <= 0:
                    raise BlockingIOError()
                n = min(len(buf), self.allow)
                sent_chunks.append(bytes(buf[:n]))
                self.allow -= n
                return n

        sock = SlowSock()
        c = vtabs.HubClient(sock)
        # Partially send frame 1 (5 of 10 bytes); queue frames 2 and 3 while stalled.
        sock.allow = 5
        self.assertTrue(c.queue(b"<FRAME_01>"))
        self.assertTrue(c.queue(b"<FRAME_02>"))
        self.assertTrue(c.queue(b"<FRAME_03>"))
        # Drain everything: frame 1 must finish intact, frame 2 dropped, frame 3 delivered whole.
        sock.allow = 100
        self.assertTrue(c.flush())
        self.assertEqual(b"".join(sent_chunks), b"<FRAME_01><FRAME_03>")

    def test_hub_socket_path_uses_private_0700_dir_for_long_cache_paths(self):
        long_cache = "/" + "a" * 95
        with patch.dict(os.environ, {"XDG_CACHE_HOME": long_cache}, clear=False), \
                patch.object(vtabs, "SOCKET", "/tmp/test-long-sock"):
            p = vtabs.hub_socket_path()
            self.assertLess(len(os.fsencode(p)), 100)
            st = p.parent.lstat()
            self.assertEqual(st.st_uid, os.geteuid())
            self.assertEqual(st.st_mode & 0o077, 0)

    def test_process_popup_is_non_blocking_and_inherits_pane_context(self):
        started = []
        waited = []

        class FakePopen:
            def __init__(self, argv, **kw):
                started.append((argv, kw.get("env")))

            def wait(self):
                waited.append(True)
                return 0

        with patch.object(vtabs, "SOCKET", "/tmp/test-popup-sock"), \
                patch.object(vtabs, "_TMUX_PANE_CTX", "%77"), \
                patch.object(vtabs.subprocess, "Popen", FakePopen):
            vtabs.process_popup("%5")
        time.sleep(0.05)
        self.assertEqual(len(started), 1)
        argv, env = started[0]
        self.assertIn("display-popup", argv)
        self.assertEqual(env["TMUX_PANE"], "%77")
        self.assertEqual(env["TMUX"], "/tmp/test-popup-sock,0,0")
        self.assertEqual(waited, [True])

    def test_cells_and_clip_ascii_and_unicode_parity(self):
        for s in ("", "hello", "1234567890", "✳ Task", "↳1 αβγ", "日本語test", "e\u0301clair"):
            expected = sum(
                0 if vtabs.unicodedata.combining(c)
                else (2 if vtabs.unicodedata.east_asian_width(c) in "WF" else 1)
                for c in s
            )
            self.assertEqual(vtabs.cells(s), expected, s)
            for w in (0, 1, 3, 5, 20):
                for ell in (False, True):
                    c = vtabs.clip(s, w, ellipsis=ell)
                    self.assertLessEqual(vtabs.cells(c), w, (s, w, ell, c))

    def test_click_uses_last_painted_rows(self):
        bar = vtabs.Sidebar("%0")
        bar.panes = [pane(pane_id="%0", sidebar=True), pane(pane_id="%1")]
        bar.me = bar.panes[0]
        bar.last_rows = [([("hdr", "")], None, False), ([("row", "")], "$0:@2", False)]
        with patch.object(vtabs, "tmux", return_value=subprocess.CompletedProcess([], 0, "", "")) as tmux, \
                patch.object(vtabs, "build", side_effect=AssertionError("should use last_rows")):
            bar.keys(b"\x1b[<0;5;2M")
        self.assertEqual(tmux.call_args.args[:3], ("switch-client", "-t", "$0:@2"))


class TaggedRemoteTests(unittest.TestCase):
    """Panes that show a remote tmux through a wrapper (session-move attach)."""

    TAG = "erb-main3|moved|ntfy-alerts-7373"

    def test_remote_tag_carries_host_socket_and_session(self):
        info = vtabs.remote_tag({"@vtabs-remote": self.TAG})
        self.assertEqual(info["host"], "erb-main3")
        self.assertEqual(info["argv_session"], "ntfy-alerts-7373")
        self.assertEqual(info["conn"][-2:], ("--", "erb-main3"))
        # The default server needs no socket element; bad tags are ignored.
        self.assertEqual(vtabs.remote_tag({"@vtabs-remote": "box||"})["conn"], ("--", "box"))
        for bad in ("", "box", "box|moved", "b;ox|moved|s", "box|mo ved|s", "a|b|c|d"):
            self.assertIsNone(vtabs.remote_tag({"@vtabs-remote": bad}), bad)
        # The wrapper's pid: a tag it left behind (respawn-pane -k, crash) stops counting.
        live = vtabs.remote_tag({"@vtabs-remote": f"{self.TAG}|{os.getpid()}"})
        self.assertEqual(live["argv_session"], "ntfy-alerts-7373")
        dead = subprocess.Popen(["true"])
        dead.wait()
        self.assertIsNone(vtabs.remote_tag({"@vtabs-remote": f"{self.TAG}|{dead.pid}"}))
        self.assertIsNone(vtabs.remote_tag({"@vtabs-remote": f"{self.TAG}|notapid"}))
        stale = pane(pane_current_command="fish", pane_title="✳ old", pane_current_path="/home/u/proj")
        stale["@vtabs-remote"] = f"{self.TAG}|{dead.pid}"
        self.assertFalse(vtabs.is_remote_pane(stale))
        self.assertEqual(vtabs.pane_label(stale), "proj/")  # a plain shell again
        # Its own cache: the moved server is not the host's default server.
        self.assertNotEqual(vtabs.conn_key("erb-main3", info["conn"]), vtabs.conn_key("erb-main3", ("--", "erb-main3")))

    def test_ssh_command_points_every_remote_tmux_at_the_socket(self):
        conn = vtabs.remote_tag({"@vtabs-remote": self.TAG})["conn"]
        cmd = vtabs.ssh_command(conn, "tmux list-panes -a -F x && tmux list-clients -F y")
        self.assertEqual(cmd[-3:], ["--", "erb-main3", "tmux -L moved list-panes -a -F x && tmux -L moved list-clients -F y"])
        self.assertFalse(any(c.startswith(vtabs.TMUX_SOCKET_ARG) for c in cmd))
        plain = vtabs.ssh_command(("--", "box"), "tmux select-window -t s:@1")
        self.assertEqual(plain[-1], "tmux select-window -t s:@1")

    def test_remote_children_reads_the_tag_without_ps(self):
        wrapped = pane(pane_pid="70", pane_current_command="fish")
        wrapped["@vtabs-remote"] = self.TAG
        plain = pane(pane_id="%2", pane_pid="71", pane_current_command="fish")
        with patch.object(vtabs.subprocess, "run", side_effect=AssertionError("no ps for tagged panes")):
            got = vtabs.remote_children([wrapped, plain])
        self.assertEqual(set(got), {"70"})
        self.assertEqual(got["70"]["argv_session"], "ntfy-alerts-7373")
        self.assertTrue(vtabs.is_remote_pane(wrapped))
        self.assertFalse(vtabs.is_remote_pane(plain))

    def test_view_resolves_the_tagged_session_and_labels_by_title(self):
        wrapped = pane(pane_pid="70", pane_current_command="fish", pane_title="✳ Ntfy alerts channel access")
        wrapped["@vtabs-remote"] = self.TAG
        self.assertEqual(vtabs.pane_label(wrapped), "Ntfy alerts channel access")  # not the shell's folder
        moved = [
            remote_pane(session_name="ntfy-alerts-7373", window_id="@1", pane_current_command="claude",
                        pane_title="✳ Ntfy alerts channel access"),
            remote_pane(session_name="degraded-tank-2109", window_id="@2", pane_id="%2",
                        pane_current_command="claude", pane_title="✳ Degraded tank on server3"),
        ]  # fmt: skip
        r = vtabs.Remotes()
        with patch.object(vtabs.subprocess, "run", side_effect=AssertionError("no ps")):
            r.discover([wrapped])
        self.assertIn("70", r.hosts)
        # The tag names the session even when another one is the server's only attached client
        # (this pane reconnecting after sleep): the attach heuristic must not win.
        clients = [{"session": "degraded-tank-2109", "size": "32x20", "activity": 1}]
        with patch.object(vtabs, "load_remote", return_value=(moved, clients)), patch.object(vtabs, "tmux"):
            view = r.view([wrapped], now=1000)
        self.assertEqual(view[key(wrapped)]["session"], "ntfy-alerts-7373")
        self.assertEqual(view[key(wrapped)]["host"], "erb-main3")


class AgentUnderShellTests(unittest.TestCase):
    def label(self, shell, title, state):
        p = pane(pane_current_command=shell, pane_title=title, pane_current_path="/home/u/proj")
        p["@agent-state"] = state
        return vtabs.pane_label(p)

    def test_running_agent_under_a_shell_shows_its_title(self):
        for shell in ("fish", "zsh", "bash"):
            self.assertEqual(self.label(shell, "✳ Ntfy alerts channel access", "done"), "Ntfy alerts channel access")
            self.assertEqual(self.label(shell, "✦ Hill-Climb Agent Fleet Optimization", "idle"),
                             "Hill-Climb Agent Fleet Optimization")
            self.assertEqual(self.label(shell, "⠂ Busy one", "working"), "Busy one")

    def test_a_title_the_agent_left_behind_does_not_count(self):
        # bash/zsh keep an exited agent's title; SessionEnd has cleared @agent-state.
        for shell in ("fish", "zsh", "bash"):
            self.assertEqual(self.label(shell, "✳ Fix login bug", ""), "proj/")
            self.assertEqual(self.label(shell, "cd ~/Programming/activitywatch", "done"), "proj/")
            self.assertEqual(self.label(shell, "", ""), "proj/")


class TranscriptTitleTests(unittest.TestCase):
    """A claude pane still titled with its launch command gets its transcript's title."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        for cache in (vtabs._SESSION_IDS, vtabs._TRANSCRIPT_PATHS, vtabs._TRANSCRIPT_TITLES):
            cache.clear()
        (self.home / ".claude/sessions").mkdir(parents=True)
        (self.home / ".claude/projects/-home-u").mkdir(parents=True)
        (self.home / ".claude/sessions/999.json").write_text(json.dumps({"sessionId": "abc-123", "pid": 999}))
        self.transcript = self.home / ".claude/projects/-home-u/abc-123.jsonl"
        self.transcript.write_text(
            json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n"
            + json.dumps({"type": "ai-title", "aiTitle": "Privacy filter regex gaps"}) + "\n"
        )
        patcher = patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def label(self, title, cmd="claude", **kw):
        return vtabs.pane_label(pane(pane_pid="999", pane_current_command=cmd, pane_title=title, **kw))

    def test_launch_command_title_falls_back_to_the_transcript(self):
        for title in ("claude --dangerously-skip-permissions 'h", "✳ claude --resume", "claude"):
            vtabs._SESSION_IDS.clear()
            self.assertEqual(self.label(title), "Privacy filter regex gaps", title)

    def test_a_rename_wins_and_appended_titles_are_picked_up(self):
        self.assertEqual(self.label("claude"), "Privacy filter regex gaps")
        with open(self.transcript, "a") as f:
            f.write(json.dumps({"type": "custom-title", "customTitle": "Renamed by Erik"}) + "\n")
            f.write(json.dumps({"type": "ai-title", "aiTitle": "Later AI title"}) + "\n")
        self.assertEqual(self.label("claude"), "Renamed by Erik")

    def test_a_half_written_record_is_read_once_complete(self):
        self.assertEqual(self.label("claude"), "Privacy filter regex gaps")
        record = json.dumps({"type": "custom-title", "customTitle": "Renamed mid-write"}) + "\n"
        with open(self.transcript, "a") as f:
            f.write(record[:20])
        self.assertEqual(self.label("claude"), "Privacy filter regex gaps")
        with open(self.transcript, "a") as f:
            f.write(record[20:])
        self.assertEqual(self.label("claude"), "Renamed mid-write")

    def test_real_titles_and_other_panes_are_left_alone(self):
        self.assertEqual(self.label("✳ Wiki facts extraction depth"), "Wiki facts extraction depth")
        self.assertEqual(self.label("claude --resume", cmd="vim"), "claude --resume")
        gone = subprocess.Popen(["true"])  # a pid with no children and no sessions file
        gone.wait()
        no_session = pane(pane_pid=str(gone.pid), pane_current_command="claude", pane_title="claude --resume")
        self.assertEqual(vtabs.pane_label(no_session), "claude --resume")  # nothing better known


if __name__ == "__main__":
    unittest.main()
