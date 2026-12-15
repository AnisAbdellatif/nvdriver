"""The git-fixture tests must not write into the repository named by an inherited GIT_DIR (a hook exports one)."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


@unittest.skipUnless(shutil.which("git"), "Git required")
class GitIsolationTests(unittest.TestCase):
    def run_under_git_dir(self, module):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "decoy"  # throwaway repo standing in for the real one (what a hook's GIT_DIR names)
            subprocess.run(["git", "init", "-q", str(work)], check=True)
            decoy = work / ".git"
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env.update(GIT_DIR=str(decoy), GIT_AUTHOR_NAME="x", GIT_AUTHOR_EMAIL="x@example.invalid",
                       GIT_COMMITTER_NAME="x", GIT_COMMITTER_EMAIL="x@example.invalid")
            run = subprocess.run([sys.executable, "-m", "unittest", "-q", module], cwd=HERE, env=env,
                                 capture_output=True, text=True, timeout=600)
            commits = subprocess.run(["git", "--git-dir", str(decoy), "rev-list", "--all", "--count"],
                                     capture_output=True, text=True)
            self.assertEqual(commits.stdout.strip(), "0", f"{module} committed into the inherited GIT_DIR")
            bare = subprocess.check_output(["git", "--git-dir", str(decoy), "config", "core.bare"], text=True).strip()
            self.assertEqual(bare, "false", f"{module} changed core.bare of the inherited GIT_DIR")
            return run

    def test_build_receipt(self):
        self.assertEqual(self.run_under_git_dir("test_build_receipt").returncode, 0)

    def test_qualification_cargo(self):
        self.assertEqual(self.run_under_git_dir("test_qualification_cargo").returncode, 0)


if __name__ == "__main__":
    unittest.main()
