import subprocess
import sys
from importlib import import_module
from pathlib import Path

import pytest

from hooks.doctrine import budget, slicer

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("doctrine-slicer-budget-fresh-check")
def test_registered_check_passes_in_a_fresh_process() -> None:
    script = (
        "import sys; from scripts.feature_checks.register import Register; "
        "assert 'pytest' not in sys.modules; assert Register()['doctrine-slicer-budget']()"
    )
    done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.mark.feature("doctrine-slicer-budget-fresh-check")
def test_check_refuses_a_broken_slice(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(text: str, number: str, depth: int | None = None) -> str:
        return ""

    monkeypatch.setattr(slicer, "slice", missing)
    assert import_module("scripts.feature_checks.doctrine_slicer_budget").read() is False


@pytest.mark.feature("doctrine-slicer-budget-fresh-check")
def test_check_refuses_unlimited_measurement(monkeypatch: pytest.MonkeyPatch) -> None:
    def unlimited(kind: str, text: str) -> None:
        return None

    monkeypatch.setattr(budget, "measure", unlimited)
    assert import_module("scripts.feature_checks.doctrine_slicer_budget").read() is False
