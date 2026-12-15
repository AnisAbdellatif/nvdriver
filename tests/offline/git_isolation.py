"""Keep fixture Git repositories away from the repository that runs the tests."""
import os
import subprocess
from unittest.mock import patch


def fixture_env():
    """Detach from the caller's repository without discarding its Git configuration policy."""
    names = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True,
                                    env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}).split()
    # Git calls these local too, but dropping them can undo caller overrides
    # for signing and hooks. GIT_CONFIG itself can name a repo file; drop it.
    local = set(names) - {"GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"}
    return {key: value for key, value in os.environ.items() if key not in local}


def isolate_git_env(case):
    """Apply the same policy to direct fixture runs and restore it after the test."""
    env = patch.dict(os.environ, fixture_env(), clear=True)
    env.start()
    case.addCleanup(env.stop)
