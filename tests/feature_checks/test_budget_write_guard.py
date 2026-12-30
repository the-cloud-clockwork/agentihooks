"""The live check of the budget write guard passes on this tree and fails once the guard lets a long text through."""

import subprocess
import sys
from pathlib import Path

import pytest

from hooks.doctrine import budget
from scripts.feature_checks import budget_write_guard

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("budget-write-guard")
def test_the_registered_check_passes_in_a_fresh_process() -> None:
    script = "from scripts.feature_checks.register import Register; assert Register()['budget-write-guard']()"
    done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.mark.feature("budget-write-guard")
def test_the_check_fails_once_the_limit_is_lifted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(budget.LIMITS, "skill_description", 1_025)
    assert budget_write_guard.held() is False
