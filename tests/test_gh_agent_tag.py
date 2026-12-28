"""home/.bin/gh and gh-agent-tag: the hidden tag on comments agents post.

Run with python3 -m unittest discover -s tests. The real gh is a stub that prints
its arguments and stdin as JSON, so nothing is posted.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

BIN = Path(__file__).resolve().parents[1] / "home/.bin"
TAG = "<!-- erbot -->"
STUB = """#!/usr/bin/env python3
import json, sys
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
args = []
for a in sys.argv[1:]:
    flag, at, fd = a.partition("/dev/fd/")
    args.append(flag + open(at + fd, encoding="utf-8", errors="replace").read() if at else a)
print(json.dumps({"args": args, "stdin": stdin}))
sys.exit(3 if "fail" in sys.argv else 0)
"""

loader = SourceFileLoader("gh_agent_tag", str(BIN / "gh-agent-tag"))
spec = importlib.util.spec_from_loader("gh_agent_tag", loader)
helper = importlib.util.module_from_spec(spec)
loader.exec_module(helper)


class ShimTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        stub = self.home / "real/gh"
        stub.parent.mkdir()
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.path = f"{BIN}:{stub.parent}:{os.environ['PATH']}"

    def run_gh(self, *args, stdin="", mode="on", shim=BIN / "gh", rc=0):
        env = {**os.environ, "PATH": self.path, "ERBOT_TAG": mode}
        r = subprocess.run([shim, *args], input=stdin, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, rc, r.stderr)
        self.stderr = r.stderr
        out = json.loads(r.stdout)
        return out["args"], out["stdin"]

    def unchanged(self, *args, **kwargs):
        got, stdin = self.run_gh(*args, **kwargs)
        self.assertEqual(got, list(args))
        self.assertEqual(stdin, kwargs.get("stdin", ""))

    def test_body_flags(self):
        for flags in (["--body", "hi"], ["--body=hi"], ["-b", "hi"], ["-bhi"], ["-b=hi"]):
            for kind in ("pr", "issue"):
                args, _ = self.run_gh(kind, "comment", "5", "-R", "o/r", *flags)
                self.assertEqual(args[:3], [kind, "comment", "5"])
                self.assertEqual(args[-1], f"--body=hi\n\n{TAG}")
                self.assertEqual(args[3:5], ["-R", "o/r"])

    def test_repo_flag_before_subcommand(self):
        args, _ = self.run_gh("pr", "-R", "o/comment", "comment", "5", "-b", "hi")
        self.assertEqual(args[:4], ["pr", "-R", "o/comment", "comment"])
        self.assertEqual(args[-1], f"--body=hi\n\n{TAG}")

    def test_body_file(self):
        args, stdin = self.run_gh("pr", "comment", "5", "--body-file", "-", stdin="`x` $1 å\n")
        self.assertEqual((args[-2:], stdin), (["--body-file", "-"], f"`x` $1 å\n\n{TAG}"))
        path = self.home / "body.md"
        path.write_text("from a file\n")
        args, stdin = self.run_gh("issue", "comment", "5", "-F", str(path))
        self.assertEqual((args[-2:], stdin), (["--body-file", "-"], f"from a file\n\n{TAG}"))
        self.assertEqual(path.read_text(), "from a file\n")

    def test_stdin_survives_when_not_tagged(self):
        self.unchanged("pr", "comment", "5", "--body-file", "-", stdin="@codex review\n")

    def test_review_and_close(self):
        args, _ = self.run_gh("pr", "review", "5", "-ab", "LGTM")
        self.assertEqual(args[3:], ["-a", f"--body=LGTM\n\n{TAG}"])
        args, _ = self.run_gh("pr", "review", "5", "-c", "-b", "note")
        self.assertEqual(args[3:], ["-c", f"--body=note\n\n{TAG}"])
        self.unchanged("pr", "review", "5", "--comment=true")
        args, _ = self.run_gh("issue", "close", "5", "-r", "completed", "-c", "done")
        self.assertEqual(args[3:], ["-r", "completed", f"--comment=done\n\n{TAG}"])

    def test_rest_fields(self):
        for path in (
            "repos/o/r/issues/5/comments",
            "/repos/o/r/pulls/5/comments/77/replies",
            "repos/{owner}/{repo}/pulls/5/reviews",
            "https://api.github.com/repos/o/r/pulls/5/comments",
        ):
            args, _ = self.run_gh("api", path, "-f", "body=Fixed", "--jq", ".id")
            self.assertEqual(
                args, ["api", path, "--raw-field", f"body=Fixed\n\n{TAG}", "--jq", ".id"]
            )
        path = self.home / "b.md"
        path.write_text("@file text")
        args, _ = self.run_gh("api", "repos/o/r/issues/5/comments", "-F", f"body=@{path}")
        self.assertEqual(args[2:], ["--field", f"body=@@file text\n\n{TAG}"])
        args, _ = self.run_gh("api", "repos/o/r/issues/5/comments", "-F", "body=@-", stdin="in")
        self.assertEqual(args[2:], ["--field", f"body=@in\n\n{TAG}"])
        self.unchanged("api", "repos/o/r/issues/5/comments", "-F", "body=@-", stdin="@codex review")

    def test_process_substitution(self):
        def run(command):
            env = {**os.environ, "PATH": self.path, "ERBOT_TAG": "on"}
            r = subprocess.run(
                ["bash", "-c", command], env=env, input="", capture_output=True, text=True, timeout=30
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)

        out = run("gh pr comment 5 --body-file <(printf hi)")
        self.assertEqual((out["args"][-1], out["stdin"]), ("-", f"hi\n\n{TAG}"))
        out = run("gh pr comment 5 --body-file <(printf '@codex review')")
        self.assertEqual(out["args"][-1], "@codex review")
        out = run("gh api graphql -F query=@<(printf 'query{viewer{login}}') -f b=1")
        self.assertEqual(out["args"][3], "query=@query{viewer{login}}")
        out = run("gh api repos/o/r/issues/5/comments --input <(printf 'not json')")
        self.assertEqual(out["args"][-1], "not json")
        out = run("gh pr comment 5 --body-file <(printf 'caf\\351')")  # not UTF-8
        self.assertEqual(out["args"][-1], "caf\ufffd")
        out = run("gh pr comment 5 --body-file /dev/stdin <<< '@codex review'")
        self.assertEqual(out["args"][-1], "@codex review\n")

    def test_long_body_from_a_file(self):
        # Valid for GitHub (65,536 characters), too long for one argument on Linux.
        body = "\u6f22" * 60000
        path = self.home / "long.md"
        path.write_text(body, encoding="utf-8")
        args, _ = self.run_gh("api", "repos/o/r/issues/5/comments", "-F", f"body=@{path}")
        self.assertEqual(args[3], f"body=@{body}\n\n{TAG}")

    def test_rest_json_input(self):
        review = {"event": "COMMENT", "body": "", "comments": [{"path": "a", "body": "nit"}]}
        args, stdin = self.run_gh(
            "api", "repos/o/r/pulls/5/reviews", "--input", "-", stdin=json.dumps(review)
        )
        review["comments"][0]["body"] = f"nit\n\n{TAG}"
        self.assertEqual((args[2:], json.loads(stdin)), (["--input", "-"], review))

    def test_graphql(self):
        reply = "mutation($t:ID!,$b:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$t,body:$b}){comment{id}}}"
        args, _ = self.run_gh("api", "graphql", "-f", f"query={reply}", "-f", "t=T", "-f", "b=ok")
        self.assertEqual(args[3], f"query={reply}")
        self.assertEqual(args[4:], ["-f", "t=T", "--raw-field", f"b=ok\n\n{TAG}"])
        literal = 'mutation{addComment(input:{subjectId:"S",body:"say \\"hi\\""}){clientMutationId}}'
        args, _ = self.run_gh("api", "graphql", "-f", f"query={literal}")
        self.assertIn(f'body:"say \\"hi\\"\\n\\n{TAG}"', args[3])
        self.assertIn('subjectId:"S"', args[3])
        text = 'mutation{addComment(input:{subjectId:"S",body:"""set body: "hi"\nthere"""}){clientMutationId}}'
        args, _ = self.run_gh("api", "graphql", "-f", f"query={text}")
        self.assertIn(f'body:"""set body: "hi"\nthere\n\n{TAG}\n"""}})', args[3])

    def test_graphql_indented_block(self):
        text = 'mutation{addComment(input:{body:"""\n    one\n      two\n    """}){clientMutationId}}'
        self.assertIn(f"      two\n    \n\n    {TAG}\n", helper.tag_literals(text))

    def test_graphql_input_object(self):
        query = "mutation($input:AddCommentInput!){addComment(input:$input){clientMutationId}}"
        args, _ = self.run_gh(
            "api", "graphql", "-f", f"query={query}", "-f", "input[subjectId]=S", "-f", "input[body]=ok"
        )
        self.assertEqual(args[4:], ["-f", "input[subjectId]=S", "--raw-field", f"input[body]=ok\n\n{TAG}"])
        request = {"query": query, "variables": {"input": {"subjectId": "S", "body": "ok"}}}
        _, stdin = self.run_gh("api", "graphql", "--input", "-", stdin=json.dumps(request))
        request["variables"]["input"]["body"] = f"ok\n\n{TAG}"
        self.assertEqual(json.loads(stdin), request)

    def test_not_comments(self):
        self.unchanged("pr", "create", "--title", "comment", "--body", "b")
        self.unchanged("issue", "edit", "5", "--body", "comment")
        self.unchanged("pr", "comment", "5", "--delete-last", "--yes")
        self.unchanged("api", "repos/o/r/issues", "-f", "title=comments", "-f", "body=b")
        self.unchanged("api", "-X", "GET", "repos/o/r/issues/5/comments", "-f", "since=x")
        self.unchanged("api", "-X", "DELETE", "repos/o/r/issues/comments/5", "-f", "body=x")
        self.unchanged("api", "graphql", "-f", "query=query{viewer{login}}", "-f", "b=comments")
        issue = 'mutation{createIssue(input:{repositoryId:"R",title:"t",body:"b"}){issue{id}}}'
        self.unchanged("api", "graphql", "-f", f"query={issue}")
        self.unchanged("run", "list")
        self.unchanged()

    def test_off_and_exit_code(self):
        self.unchanged("pr", "comment", "5", "-b", "Erik's own words", mode="off")
        self.run_gh("pr", "comment", "fail", "-b", "x", rc=3)

    def test_failure_posts_the_original(self):
        self.unchanged("pr", "comment", "5", "--body-file", "/nonexistent")
        self.assertIn("not tagged", self.stderr)
        self.unchanged("api", "repos/o/r/issues/5/comments", "--input", "-", stdin="not json")
        self.assertIn("not tagged", self.stderr)

    def test_through_a_symlink(self):
        link = self.home / "bin/gh"
        link.parent.mkdir()
        link.symlink_to(BIN / "gh")
        self.path = f"{link.parent}:{self.path}"
        args, _ = self.run_gh("pr", "comment", "5", "-b", "hi", shim=link)
        self.assertEqual(args[-1], f"--body=hi\n\n{TAG}")


class FallbackTests(unittest.TestCase):
    def test_original_is_posted_if_the_tagged_command_cannot_start(self):
        calls = []

        def execv(path, argv):
            calls.append(argv)
            if len(calls) == 1:
                raise OSError(7, "Argument list too long")

        argv = ["gh-agent-tag", "/real/gh", "pr", "comment", "5", "-b", "hi"]
        with mock.patch.object(helper.sys, "argv", argv), mock.patch.object(
            helper, "run_by_agent", return_value=True
        ), mock.patch.object(helper.os, "execv", execv), mock.patch.object(helper.sys, "stderr"):
            helper.main()
        self.assertEqual(calls[0][-1], f"--body=hi\n\n{TAG}")
        self.assertEqual(calls[1], ["/real/gh", "pr", "comment", "5", "-b", "hi"])


class TagTests(unittest.TestCase):
    def test_left_alone(self):
        for body in (
            "@codex review",
            "@dependabot squash and merge\n",
            "@dependabot ignore this major version",
            "@coderabbitai full review",
            "/gemini review",
            "@greptileai review\n\n<!-- greptile-helper head-sha: abc -->",
            f"done\n\n{TAG}",
            f"done\r\n\r\n{TAG}\r\n",
            "",
        ):
            self.assertEqual(helper.tag(body), body)

    def test_tagged(self):
        for body in (
            "@TimeToBuildBob review",
            "@codex review\n\nMind the parser.",
            "@coderabbitai this is intentional; the fallback covers it",
            "@codex review found this, but the lock already covers it.",
            "/tmp is wiped on boot so this is fine",
            f"The shim adds `{TAG}` to comments.",
        ):
            self.assertEqual(helper.tag(body), f"{body}\n\n{TAG}")

    def test_bob_still_sees_his_trigger(self):
        # The pattern his event processor and review sweep use.
        pattern = r"(?im)^[ \t]*@TimeToBuildBob[ \t]+review[ \t]*\r?$"
        self.assertRegex(helper.tag("@TimeToBuildBob review"), pattern)


class AgentTests(unittest.TestCase):
    def test_process_names(self):
        for command in (
            "claude --resume x",
            "/opt/homebrew/bin/codex exec",
            "node /usr/local/bin/codex",
            "/x/python3.12 /home/erb/.local/bin/gptme -n hi",
            "agy -p x",
        ):
            self.assertTrue(helper.is_agent(command), command)
        for command in ("-fish", "tmux -f claude", "vim codex", "python3 x.py", "ssh claude", ""):
            self.assertFalse(helper.is_agent(command), command)

    def run_by_agent(self, tty, above, panes=None):
        env = {k: v for k, v in os.environ.items() if k not in ("ERBOT_TAG", "TMUX")}
        if panes is not None:
            env["TMUX"] = "/tmp/tmux/default,1,0"

        def run(command, **_):
            out = "ttys005\n" if command[0] == "ps" else panes
            return subprocess.CompletedProcess(command, 0, stdout=out)

        opened = {"return_value": os.open(os.devnull, os.O_RDWR)} if tty else {"side_effect": OSError}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            helper, "ancestors", return_value=above
        ), mock.patch.object(helper.os, "open", **opened), mock.patch.object(
            helper.subprocess, "run", run
        ):
            return helper.run_by_agent()

    def test_person_or_agent(self):
        self.assertFalse(self.run_by_agent(True, ["-fish", "tmux new"]))
        self.assertTrue(self.run_by_agent(True, ["bash -lc x", "codex"]))
        self.assertTrue(self.run_by_agent(False, ["-fish"]))

    def test_tmux_pane_nobody_sees(self):
        above = ["-fish", "tmux new"]
        self.assertTrue(self.run_by_agent(True, above, "/dev/ttys004 1\n/dev/ttys005 0\n"))
        self.assertFalse(self.run_by_agent(True, above, "/dev/ttys004 0\n/dev/ttys005 1\n"))
        self.assertFalse(self.run_by_agent(True, above, "/dev/ttys005 0\n/dev/ttys005 2\n"))
        # A terminal window started from a pane that has since been detached.
        self.assertFalse(self.run_by_agent(True, above, "/dev/ttys004 0\n"))
        self.assertFalse(self.run_by_agent(True, above, ""))

    def test_ancestors_reach_this_process(self):
        script = (
            "import types; from importlib.machinery import SourceFileLoader as L; "
            f"m = types.ModuleType('h'); L('h', {str(BIN / 'gh-agent-tag')!r}).exec_module(m); "
            "print(list(m.ancestors()))"
        )
        parent = ["bash", "-c", '"$0" -c "$1"; true', "python3", script]
        r = subprocess.run(parent, capture_output=True, text=True)
        self.assertIn("bash -c", r.stdout, r.stderr)


if __name__ == "__main__":
    unittest.main()
