"""The local only conditions smoke script, run against a fixture agentihooks home."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.unit


@pytest.mark.feature("conditions-local-only-detected")
def test_the_smoke_lists_a_runtime_condition_then_passes_once_it_is_gone(tmp_path: Path) -> None:
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/packaging/conditions-local-only-smoke.sh")],
        env={**os.environ, "SMOKE_PYTHON": sys.executable, "TMPDIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Conditions local only smoke: a runtime store condition is listed and the check exits 1.",
        "Conditions local only smoke: with no runtime condition the check exits 0.",
    ]
