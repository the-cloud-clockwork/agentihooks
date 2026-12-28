import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.swarm import fresh_proof


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_registered_check_plays_both_launch_orders_for_the_last_resource_slot() -> None:
    assert fresh_proof.CHECKS["successor-remote-slot"]()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_registered_check_refutes_the_admission_code_before_the_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import successor_remote_slot

    root = Path(__file__).resolve().parents[2]
    source = subprocess.check_output(
        ["git", "show", "b940dac9e2:scripts/launch_admission.py"], cwd=root, text=True, timeout=30
    )
    previous = tmp_path / "before_admission.py"
    previous.write_text(source)
    spec = importlib.util.spec_from_file_location("scripts.before_admission", previous)
    assert spec is not None and spec.loader is not None
    before = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, before)
    spec.loader.exec_module(before)
    monkeypatch.setattr(successor_remote_slot, "guard", before)
    assert successor_remote_slot.holds() is False
