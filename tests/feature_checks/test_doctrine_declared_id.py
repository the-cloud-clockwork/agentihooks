from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.feature_checks import doctrine_declared_id
from scripts.profiles import doctrine

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("doctrine-declared-id-fresh-check")
def test_the_registered_declared_id_check_passes_in_a_fresh_process() -> None:
    script = (
        "import sys; from scripts.feature_checks.register import Register; "
        "assert 'pytest' not in sys.modules; assert Register()['doctrine-declared-id']()"
    )
    done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.mark.feature("doctrine-declared-id-fresh-check")
@pytest.mark.parametrize("fault", ["declared names lost", "other layer refused", "unknown id accepted"])
def test_the_declared_id_check_refuses_each_fault(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    actual = doctrine._shelved
    if fault == "declared names lost":
        monkeypatch.setattr(doctrine, "_declared_names", lambda found: {})
    elif fault == "other layer refused":
        monkeypatch.setattr(doctrine, "_shelved", lambda shelf, doc_id: "")
    else:
        monkeypatch.setattr(doctrine, "_shelved", lambda shelf, doc_id: actual(shelf, doc_id) or "OTHER#9")
    assert doctrine_declared_id.read() is False
