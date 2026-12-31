"""
Tests for scripts/ci_push.sh branch guard.

Verifies that the script exits 0 and prints the skip message when
GITHUB_REF is not refs/heads/main — without calling any git network
commands.  Does NOT test the actual push path (that would require a
real git remote and would be destructive).
"""

import os
import shutil
import subprocess
import sys

import pytest

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), '..'))
CI_PUSH   = os.path.join(REPO_ROOT, 'scripts', 'ci_push.sh')

bash_missing = shutil.which('bash') is None


def _run(ref: str) -> tuple[int, str]:
    """Run ci_push.sh with the given GITHUB_REF. Returns (returncode, combined output)."""
    env = {**os.environ, 'GITHUB_REF': ref}
    result = subprocess.run(
        ['bash', CI_PUSH],
        env=env,
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout + result.stderr


@pytest.mark.skipif(bash_missing, reason='bash not in PATH')
class TestCiPushGuard:
    def test_non_main_branch_exits_zero(self):
        code, _ = _run('refs/heads/fix/my-feature')
        assert code == 0

    def test_non_main_branch_prints_skip_message(self):
        _, out = _run('refs/heads/fix/my-feature')
        assert 'not on main' in out
        assert 'push skipped' in out

    def test_empty_ref_exits_zero(self):
        code, _ = _run('')
        assert code == 0

    def test_empty_ref_prints_skip_message(self):
        _, out = _run('')
        assert 'not on main' in out
        assert 'push skipped' in out

    def test_arbitrary_non_main_ref_exits_zero(self):
        for ref in ('refs/heads/feature-x', 'refs/pull/42/merge', 'refs/tags/v1.0'):
            code, out = _run(ref)
            assert code == 0, f'expected exit 0 for ref={ref!r}, got {code}: {out}'

    def test_non_main_does_not_attempt_git_remote_operations(self):
        """Script must exit before any network command on non-main branches."""
        _, out = _run('refs/heads/feature-branch')
        # git fetch/rebase/push produce these substrings; none should appear
        assert 'Enumerating objects' not in out   # git push
        assert 'From ' not in out                  # git fetch
        assert 'rebasing' not in out.lower()       # git rebase
        assert 'skipped' in out                    # guard fired correctly

    def test_script_exists_and_is_readable(self):
        assert os.path.isfile(CI_PUSH), f'ci_push.sh not found at {CI_PUSH}'
