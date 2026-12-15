"""The git-fixture tests must not write into the repository named by an inherited GIT_DIR (a hook exports one)."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
# Every Git command of THIS harness runs with the caller's GIT_* variables removed (computed before the first
# Git call): the harness itself must not touch whatever repository the caller points at.
CLEAN = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def git(*args, **kw):
    return subprocess.run(["git", *args], env=CLEAN, capture_output=True, text=True, **kw)


def snapshot(root):
    """Digest of every file under `root` (git dirs, refs, packed-refs, hooks, logs, config, index, work trees)."""
    h = hashlib.sha256()
    for path in sorted(p for p in Path(root).rglob("*") if p.is_file()):
        h.update(str(path.relative_to(root)).encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


@unittest.skipUnless(shutil.which("git"), "Git required")
class GitIsolationTests(unittest.TestCase):
    def make_repo(self, tmp, name, linked=False):
        """A throwaway repo standing in for the real one. Returns (gitdir, extra env the caller would export)."""
        work = Path(tmp) / name
        self.assertEqual(git("init", "-q", str(work)).returncode, 0)
        if not linked:
            gitdir = work / ".git"
            return gitdir, dict(GIT_DIR=str(gitdir), GIT_WORK_TREE=str(work), GIT_INDEX_FILE=str(gitdir / "index"))
        ident = ["-c", "user.name=x", "-c", "user.email=x@example.invalid"]
        self.assertEqual(git("-C", str(work), *ident, "commit", "-q", "--allow-empty", "-m", "base").returncode, 0)
        self.assertEqual(git("-C", str(work), "worktree", "add", "-q", str(Path(tmp) / (name + "-wt"))).returncode, 0)
        gitdir = next((work / ".git" / "worktrees").iterdir())  # what a hook inside a linked worktree exports
        return gitdir, dict(GIT_DIR=str(gitdir))

    def run_under(self, args, exported):
        env = dict(CLEAN, **exported, GIT_AUTHOR_NAME="x", GIT_AUTHOR_EMAIL="x@example.invalid",
                   GIT_COMMITTER_NAME="x", GIT_COMMITTER_EMAIL="x@example.invalid")
        return subprocess.run([sys.executable, *args], cwd=HERE, env=env, capture_output=True, text=True, timeout=600)

    def check_module(self, module, linked):
        with tempfile.TemporaryDirectory() as tmp:
            gitdir, exported = self.make_repo(tmp, "decoy", linked)
            before = snapshot(tmp)
            bare = git("--git-dir", str(gitdir), "config", "core.bare").stdout.strip()
            run = self.run_under(["-m", "unittest", "-v", module], exported)
            # the state of the inherited repository is judged first, then the child's result
            self.assertEqual(snapshot(tmp), before, f"{module} changed the inherited repository ({'linked' if linked else 'plain'})")
            self.assertEqual(git("--git-dir", str(gitdir), "config", "core.bare").stdout.strip(), bare)
            self.assertEqual(run.returncode, 0, f"{module} failed:\n{run.stdout}\n{run.stderr}")
            return run

    def test_build_receipt(self):
        for linked in (False, True):
            with self.subTest(linked=linked):
                self.assertNotIn("skipped", self.check_module("test_build_receipt", linked).stderr)

    def test_qualification_cargo(self):
        for linked in (False, True):
            with self.subTest(linked=linked):
                if "skipped" in self.check_module("test_qualification_cargo", linked).stderr:
                    self.skipTest("Cargo, rustc or Git missing: the fixture repos were not exercised")

    def test_harness_leaves_the_callers_repository_alone(self):
        """One inner test (test_build_receipt), run with the caller's GIT_DIR/GIT_WORK_TREE/GIT_INDEX_FILE naming a
        throwaway repo, through this same harness code path."""
        with tempfile.TemporaryDirectory() as tmp:
            gitdir, exported = self.make_repo(tmp, "caller")
            before = snapshot(tmp)
            run = self.run_under(["-m", "unittest", "-q", "test_git_isolation.GitIsolationTests.test_build_receipt"], exported)
            self.assertEqual(snapshot(tmp), before, "the harness touched the caller's repository")
            self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
