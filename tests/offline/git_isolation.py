"""Keep fixture Git repositories away from the repository that runs the tests."""
import os
import subprocess
from unittest.mock import patch


def isolate_git_env(case):
    """Drop git's repository-local variables (GIT_DIR, GIT_INDEX_FILE, GIT_WORK_TREE, ...) for one test.

    A git hook exports GIT_DIR; a fixture `git -C <tmp> init/commit` then writes into the real repository
    instead of <tmp>. Same approach as test_bench_gsp_sections.py; restored by an automatic cleanup."""
    names = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True,
                                    env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}).split()
    env = patch.dict(os.environ)
    env.start()
    case.addCleanup(env.stop)
    for name in names:
        os.environ.pop(name, None)
