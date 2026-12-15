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


def snapshot(gitdir):
    """Digest of the repository's HEAD, config, refs and index (what a stray init/commit would change)."""
    h = hashlib.sha256()
    for path in sorted(p for p in Path(gitdir).rglob("*") if p.is_file()
                       and p.relative_to(gitdir).parts[0] in ("HEAD", "config", "refs", "index", "objects")):
        h.update(str(path.relative_to(gitdir)).encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


@unittest.skipUnless(shutil.which("git"), "Git required")
class GitIsolationTests(unittest.TestCase):
    def make_repo(self, tmp, name):
        work = Path(tmp) / name
        self.assertEqual(git("init", "-q", str(work)).returncode, 0)
        return work

    def run_under_git_dir(self, module, work, decoy_env=None):
        """Run a test module with GIT_DIR (and GIT_WORK_TREE, GIT_INDEX_FILE) naming `work`; only the child gets them."""
        env = dict(CLEAN, GIT_DIR=str(work / ".git"), GIT_WORK_TREE=str(work),
                   GIT_INDEX_FILE=str(work / ".git" / "index"),
                   GIT_AUTHOR_NAME="x", GIT_AUTHOR_EMAIL="x@example.invalid",
                   GIT_COMMITTER_NAME="x", GIT_COMMITTER_EMAIL="x@example.invalid")
        return subprocess.run([sys.executable, "-m", "unittest", "-q", module], cwd=HERE, env=env,
                              capture_output=True, text=True, timeout=600)

    def check_module(self, module):
        with tempfile.TemporaryDirectory() as tmp:
            work = self.make_repo(tmp, "decoy")  # throwaway repo standing in for the real one (what a hook's GIT_DIR names)
            before = snapshot(work / ".git")
            run = self.run_under_git_dir(module, work)
            self.assertEqual(snapshot(work / ".git"), before, f"{module} changed the inherited repository")
            commits = git("--git-dir", str(work / ".git"), "rev-list", "--all", "--count")
            self.assertEqual(commits.stdout.strip(), "0", f"{module} committed into the inherited GIT_DIR")
            bare = git("--git-dir", str(work / ".git"), "config", "core.bare").stdout.strip()
            self.assertEqual(bare, "false", f"{module} changed core.bare of the inherited GIT_DIR")
            return run

    def test_build_receipt(self):
        self.assertEqual(self.check_module("test_build_receipt").returncode, 0)

    def test_qualification_cargo(self):
        self.assertEqual(self.check_module("test_qualification_cargo").returncode, 0)

    def test_harness_leaves_the_callers_repository_alone(self):
        """This whole test file, run with GIT_DIR/GIT_WORK_TREE/GIT_INDEX_FILE naming a throwaway repo."""
        with tempfile.TemporaryDirectory() as tmp:
            work = self.make_repo(tmp, "caller")
            before = snapshot(work / ".git")
            config = (work / ".git" / "config").read_bytes()
            run = self.run_under_git_dir("test_git_isolation.GitIsolationTests.test_build_receipt", work)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(snapshot(work / ".git"), before, "the harness touched the caller's repository")
            self.assertEqual((work / ".git" / "config").read_bytes(), config)


if __name__ == "__main__":
    unittest.main()
