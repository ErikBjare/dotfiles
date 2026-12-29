"""Tests for session-move's check of repos the target keeps as its own clone (not Syncthing-shared)."""

import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "home", ".bin", "session-move")


def load():
    loader = importlib.machinery.SourceFileLoader("session_move", SCRIPT)
    spec = importlib.util.spec_from_loader("session_move", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class OwnCloneChecks(unittest.TestCase):
    """Calls are written with /Users/erb paths, as transcripts from erb-m2 hold them; HOME points at a temp dir."""

    def setUp(self):
        self.sm = load()
        self.home = tempfile.mkdtemp()
        self.sm.HOME = self.home
        self.repo = f"{self.home}/Programming/demo"
        os.makedirs(f"{self.repo}/pkg")
        os.makedirs(f"{self.repo}/.github/workflows")
        for p in ("pkg/a.py", "gone.py", "other.py", ".gitignore", ".github/workflows/ci.yml"):
            with open(f"{self.repo}/{p}", "w") as f:
                f.write("x\n")
        self.git("init", "-q", "-b", "master")
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
        self.git("update-ref", "refs/remotes/origin/master", "HEAD")
        # Dirty state shared by all tests; each test touches a different subset.
        self.append("pkg/a.py")
        self.append("other.py")
        self.append(".gitignore")
        self.append(".github/workflows/ci.yml")
        os.remove(f"{self.repo}/gone.py")

    def tearDown(self):
        shutil.rmtree(self.home)

    def git(self, *a):
        subprocess.run(["git", "-C", self.repo, *a], check=True, capture_output=True)

    def append(self, p):
        with open(f"{self.repo}/{p}", "a") as f:
            f.write("y\n")

    def check(self, calls, cwd=None):
        return self.sm.own_clone_checks(calls, cwd or self.home, {"Programming/demo"})

    def assertBlocks(self, result, *names):
        problems, _ = result
        self.assertEqual(len(problems), 1, result)
        for n in names:
            self.assertIn(n, problems[0])

    def test_absolute_edit_blocks(self):
        self.assertBlocks(self.check(['Edit {"file_path": "/Users/erb/Programming/demo/pkg/a.py"}']), "pkg/a.py")

    def test_untouched_dirty_file_does_not_block(self):
        problems, notes = self.check(['Bash {"command": "ls"}'], cwd=self.repo)
        self.assertEqual(problems, [])
        self.assertEqual(len(notes), 1)

    def test_relative_paths_from_repo_root_and_subdir(self):
        self.assertBlocks(self.check(['Bash {"command": "sed -i s/x/z/ pkg/a.py"}'], cwd=self.repo), "pkg/a.py")
        self.assertBlocks(self.check(['Bash {"command": "sed -i s/x/z/ a.py"}'], cwd=f"{self.repo}/pkg"), "pkg/a.py")

    def test_deleted_tracked_file_blocks(self):
        self.assertBlocks(self.check(['Bash {"command": "git rm /Users/erb/Programming/demo/gone.py"}']), "gone.py")

    def test_dot_github_and_gitignore_count(self):
        calls = ['Edit {"file_path": "/Users/erb/Programming/demo/.github/workflows/ci.yml"}',
                 'Bash {"command": "echo y >> .gitignore; cat .git/config"}']
        self.assertBlocks(self.check(calls, cwd=self.repo), ".github/workflows/ci.yml", ".gitignore")

    def test_dotdot_path_is_normalized_not_passed_to_git(self):
        # ~/Programming/other/../demo/pkg/a.py is demo's pkg/a.py; a raw "../" pathspec would make git status fatal.
        calls = ['Edit {"file_path": "/Users/erb/Programming/other/../demo/pkg/a.py"}',
                 'Edit {"file_path": "/Users/erb/Programming/demo/../elsewhere/x.py"}']
        self.assertBlocks(self.check(calls), "pkg/a.py")

    def test_failed_status_blocks(self):
        # git status exiting 128 with empty stdout must not read as clean (the check would fail open).
        real = subprocess.run

        def run(args, **kw):
            if "status" in args:
                return subprocess.CompletedProcess(args, 128, "", "fatal: simulated")
            return real(args, **kw)
        # Patch only session-move's reference, not the shared subprocess module other tests' threads use.
        shim = type("Shim", (), {"__getattr__": lambda _, n: getattr(subprocess, n), "run": staticmethod(run)})()
        self.sm.subprocess = shim
        self.addCleanup(setattr, self.sm, "subprocess", subprocess)
        self.assertBlocks(self.check(['Edit {"file_path": "/Users/erb/Programming/demo/other.py"}']), "git status failed")

    def test_relative_paths_after_cd_into_repo(self):
        # Launched elsewhere; Claude Code's Bash keeps the cwd from a `cd` across calls.
        calls = ['Bash {"command": "cd /Users/erb/Programming/demo"}', 'Bash {"command": "sed -i s/x/z/ pkg/a.py"}']
        self.assertBlocks(self.check(calls), "pkg/a.py")
        calls = ['Bash {"command": "cd /Users/erb/Programming/demo/pkg && ls"}', 'Bash {"command": "echo >> a.py"}']
        self.assertBlocks(self.check(calls), "pkg/a.py")

    def test_rename_counts_either_path(self):
        self.git("mv", "pkg/a.py", "pkg/b.py")
        self.assertBlocks(self.check(['Bash {"command": "git mv /Users/erb/Programming/demo/pkg/a.py x"}']), "pkg/b.py")

    def test_deleted_directory_blocks_but_edits_under_named_dir_do_not(self):
        os.makedirs(f"{self.repo}/lib")
        for f in ("x.py", "y.py"):
            with open(f"{self.repo}/lib/{f}", "w") as fh:
                fh.write("x\n")
        self.git("add", "lib")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "lib")
        self.git("update-ref", "refs/remotes/origin/master", "HEAD")
        shutil.rmtree(f"{self.repo}/lib")
        self.assertBlocks(self.check(['Bash {"command": "rm -r /Users/erb/Programming/demo/lib"}']), "lib/x.py")
        # pkg/a.py is edited (not deleted) by someone else; naming pkg/ alone must not block on it.
        problems, _ = self.check(['Bash {"command": "ls /Users/erb/Programming/demo/pkg"}'])
        self.assertEqual(problems, [])

    def test_structured_path_with_spaces(self):
        with open(f"{self.repo}/my notes.md", "w") as f:
            f.write("new\n")
        import json
        call = "Write " + json.dumps({"file_path": "/Users/erb/Programming/demo/my notes.md", "content": "new"})
        self.assertBlocks(self.check([call]), "my notes.md")

    def test_relative_cd_chain(self):
        calls = ['Bash {"command": "cd /Users/erb/Programming/demo"}', 'Bash {"command": "cd pkg"}',
                 'Bash {"command": "echo >> a.py"}']
        self.assertBlocks(self.check(calls), "pkg/a.py")

    def test_glob_and_folder_names_do_not_block_on_others_work(self):
        # Globs aren't expanded, and naming a folder isn't a cd into it: other.py is someone else's edit.
        problems, _ = self.check(['Bash {"command": "find . -name \'*.py\'; ls pkg; cat a.py"}'], cwd=self.repo)
        self.assertEqual(problems, [])

    def test_filenames_in_written_content_do_not_count(self):
        import json
        call = "Write " + json.dumps({"file_path": "/Users/erb/Programming/notes/n.md", "content": "see other.py"})
        problems, _ = self.check([call, 'Bash {"command": "cd /Users/erb/Programming/demo"}'])
        self.assertEqual(problems, [])
        call = "Write " + json.dumps({"file_path": "/Users/erb/Programming/notes/n.md",
                                      "content": "see /Users/erb/Programming/demo/other.py"})
        problems, _ = self.check([call])
        self.assertEqual(problems, [])

    def test_quoted_relative_name_with_spaces(self):
        with open(f"{self.repo}/my notes.md", "w") as f:
            f.write("new\n")
        self.assertBlocks(self.check(['Bash {"command": "echo hi >> \\"my notes.md\\""}'], cwd=self.repo), "my notes.md")

    def test_unpushed_commit_on_another_named_branch_blocks(self):
        self.git("checkout", "-q", "-b", "wip")
        self.git("add", "other.py")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "wip")
        self.git("checkout", "-q", "master")
        self.git("branch", "old-local")  # an unnamed local branch at master: never blocks
        self.assertBlocks(self.check(['Bash {"command": "git checkout -b wip; git commit -m x; git checkout master"}'],
                                     cwd=self.repo), "commits not pushed on wip")

    def test_quoted_absolute_path_with_spaces(self):
        with open(f"{self.repo}/my notes.md", "w") as f:
            f.write("new\n")
        self.assertBlocks(self.check(['Bash {"command": "echo hi >> \\"/Users/erb/Programming/demo/my notes.md\\""}']),
                          "my notes.md")

    def test_long_tool_input_is_read_whole(self):
        import json
        tpath = f"{self.home}/t.jsonl"
        cmd = "echo " + "x" * 5000 + " >> /Users/erb/Programming/demo/pkg/a.py"
        with open(tpath, "w") as f:
            f.write(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": cmd}}]}}) + "\n")
        self.assertBlocks(self.check(self.sm.recent_tool_use(tpath, n=None, tail=None, cap=None)), "pkg/a.py")

    def code_clone(self):
        """Make ~/code/demo a clone like the ~/Programming one (same dirty pkg/a.py), plus ~/code/alias -> demo."""
        os.makedirs(f"{self.home}/code")
        subprocess.run(["git", "clone", "-q", self.repo, f"{self.home}/code/demo"], check=True, capture_output=True)
        subprocess.run(["git", "-C", f"{self.home}/code/demo", "update-ref", "refs/remotes/origin/master", "HEAD"],
                       check=True, capture_output=True)
        with open(f"{self.home}/code/demo/pkg/a.py", "a") as f:
            f.write("y\n")
        os.symlink("demo", f"{self.home}/code/alias")

    def test_code_clone_edit_blocks(self):
        self.code_clone()
        calls = ['Edit {"file_path": "/Users/erb/code/demo/pkg/a.py"}']
        problems, _ = self.sm.own_clone_checks(calls, self.home, {"code/demo"})
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("~/code/demo", problems[0])
        self.assertIn("pkg/a.py", problems[0])

    def test_code_clone_via_symlink_counts_for_its_target(self):
        self.code_clone()
        problems, _ = self.sm.own_clone_checks(['Bash {"command": "echo >> ~/code/alias/pkg/a.py"}'], self.home,
                                               {"code/demo"})
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("~/code/demo", problems[0])

    def test_code_clone_clean_is_a_note(self):
        self.code_clone()
        problems, notes = self.sm.own_clone_checks(['Bash {"command": "cat ~/code/demo/other.py"}'], self.home,
                                                   {"code/demo"})
        self.assertEqual(problems, [])
        self.assertEqual(notes, ["~/code/demo (branch master)"])

    def test_code_repo_missing_on_target_is_a_note_when_clean(self):
        self.code_clone()
        problems, notes = self.sm.own_clone_checks(['Bash {"command": "cat ~/code/demo/other.py"}'], self.home, set())
        self.assertEqual((problems, notes), ([], ["~/code/demo (no clone there yet)"]))

    def test_code_repo_missing_on_target_blocks_on_work(self):
        self.code_clone()
        problems, _ = self.sm.own_clone_checks(['Edit {"file_path": "/Users/erb/code/demo/pkg/a.py"}'], self.home, set())
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("the target has no clone of it", problems[0])

    def test_code_alias_matches_target_name_as_written(self):
        # Here bob -> gptme-bob; the target has only a real ~/code/alias: the name the session used still matches.
        self.code_clone()
        problems, notes = self.sm.own_clone_checks(['Bash {"command": "cat ~/code/alias/other.py"}'], self.home,
                                                   {"code/alias"})
        self.assertEqual((problems, notes), ([], ["~/code/demo (branch master)"]))

    def test_code_repo_only_on_target_is_ignored(self):
        # ssh erb-main3 'cd ~/code/elsewhere && make': the target's clone, nothing of it here.
        problems, notes = self.sm.own_clone_checks(['Bash {"command": "ssh h \'cd ~/code/elsewhere && make\'"}'],
                                                   self.home, {"code/elsewhere"})
        self.assertEqual((problems, notes), ([], []))

    def test_code_absolute_symlink_resolves(self):
        self.code_clone()
        os.symlink(f"{self.home}/code/demo", f"{self.home}/code/abs")
        problems, _ = self.sm.own_clone_checks(['Bash {"command": "echo >> ~/code/abs/pkg/a.py"}'], self.home,
                                               {"code/demo"})
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("~/code/demo", problems[0])

    def test_code_new_branch_or_detached_without_new_commits_is_clean(self):
        self.code_clone()
        d = f"{self.home}/code/demo"
        subprocess.run(["git", "-C", d, "checkout", "-q", "-b", "fresh"], check=True)
        call = ['Bash {"command": "cat ~/code/demo/other.py"}']
        self.assertEqual(self.sm.own_clone_checks(call, self.home, {"code/demo"})[0], [])
        subprocess.run(["git", "-C", d, "checkout", "-q", "--detach"], check=True)
        self.assertEqual(self.sm.own_clone_checks(call, self.home, {"code/demo"})[0], [])

    def test_code_repo_without_remotes_blocks(self):
        self.code_clone()
        subprocess.run(["git", "-C", f"{self.home}/code/demo", "remote", "remove", "origin"], check=True)
        call = ['Bash {"command": "cat ~/code/demo/other.py"}']
        self.assertBlocks(self.sm.own_clone_checks(call, self.home, set()), "local-only repo")

    def test_code_symlink_into_programming_is_that_repo(self):
        os.makedirs(f"{self.home}/code")
        os.symlink("../Programming/demo", f"{self.home}/code/pd")
        call = ['Edit {"file_path": "/Users/erb/code/pd/pkg/a.py"}']
        self.assertEqual(self.sm.own_clone_checks(call, self.home, set()), ([], []))  # synced: not checked
        self.assertEqual(self.sm.own_clone_checks(call, self.home, {"code/pd"}), ([], []))  # alias on target too
        self.assertBlocks(self.sm.own_clone_checks(call, self.home, {"Programming/demo"}), "pkg/a.py")

    def test_forced_note_names_work_left_behind(self):
        n = self.sm.note("/home/erb", "erb-main3", own=["demo"], left=["~/Programming/demo (uncommitted: pkg/a.py)"])
        self.assertIn("stayed on erb-m2", n)
        self.assertIn("pkg/a.py", n)

    def test_early_edit_in_long_session_blocks(self):
        # The check must read the whole transcript, not the 200-call window used for the platform warnings.
        import json
        tpath = f"{self.home}/t.jsonl"
        def call(inp):
            return json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Edit", "input": inp}]}})
        with open(tpath, "w") as f:
            f.write(call({"file_path": "/Users/erb/Programming/demo/pkg/a.py"}) + "\n")
            for _ in range(300):
                f.write(call({"command": "ls"}) + "\n")
        self.assertEqual(self.sm.own_clone_checks(self.sm.recent_tool_use(tpath), self.home, {"Programming/demo"})[0], [])
        self.assertBlocks(self.check(self.sm.recent_tool_use(tpath, n=None, tail=None)), "pkg/a.py")

    def test_unpushed_commit_blocks(self):
        self.git("add", "other.py")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "wip")
        self.assertBlocks(self.check(['Bash {"command": "ls"}'], cwd=self.repo), "commits not pushed")


if __name__ == "__main__":
    unittest.main()
