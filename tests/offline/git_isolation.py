"""Keep fixture Git repositories away from the repository that runs the tests."""
import os
import subprocess
from unittest.mock import patch


def isolate_git_env(case):
    """Drop git's repository-local variables (GIT_DIR, GIT_INDEX_FILE, GIT_WORK_TREE, ...) for one test.

    A git hook exports GIT_DIR; a fixture `git -C <tmp> init/commit` then writes into the real repository
    instead of <tmp>. Only the repository-local variables are dropped (git rev-parse --local-env-vars); global config such as
    commit.gpgsign or core.hooksPath is not isolated here. Restored by an automatic cleanup."""
    names = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True,
                                    env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}).split()
    env = patch.dict(os.environ)
    env.start()
    case.addCleanup(env.stop)
    for name in names:
        os.environ.pop(name, None)
