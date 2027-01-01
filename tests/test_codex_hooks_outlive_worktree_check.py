"""The fresh session check of the shared Codex hook script answers no once a run from a worktree rewrites it."""

from pathlib import Path

import pytest

from scripts.feature_checks import codex_hooks_outlive_worktree
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
TAKEN = "from scripts.scheduler import service; service.installed = lambda: True; "


@pytest.mark.feature("codex-hook-script-from-installed-code")
def test_the_codex_hooks_run_after_a_worktree_that_refreshed_them_is_gone() -> None:
    assert fresh_proof.CHECKS["codex-hooks-outlive-worktree"] is codex_hooks_outlive_worktree.kept
    assert codex_hooks_outlive_worktree.kept() is True


@pytest.mark.feature("codex-hook-script-from-installed-code")
def test_the_check_fails_once_a_worktree_takes_the_hook_script(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(codex_hooks_outlive_worktree, "REFRESH", TAKEN + codex_hooks_outlive_worktree.REFRESH)
    assert codex_hooks_outlive_worktree.played(tmp_path) is False
