"""The fresh session check that the doctrine command passes a clean folder and refuses one planted fault in it."""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.feature("doctrine-drift-gate")
def test_the_registered_check_runs_the_doctrine_command_in_a_new_process() -> None:
    from scripts.feature_checks import doctrine_drift_gate
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["doctrine-drift-gate"] is doctrine_drift_gate.read
    assert doctrine_drift_gate.read() is True


@pytest.mark.feature("doctrine-drift-gate")
@pytest.mark.parametrize(("clean", "planted"), [("HELD", "HELD"), ("GONE", "GONE"), ("GONE", "HELD")])
def test_the_check_fails_once_a_clean_folder_is_refused_or_a_planted_fault_passes(
    monkeypatch: pytest.MonkeyPatch, clean: str, planted: str
) -> None:
    from scripts.feature_checks import doctrine_drift_gate

    sections = {"HELD": doctrine_drift_gate.HELD, "GONE": doctrine_drift_gate.GONE}
    monkeypatch.setattr(doctrine_drift_gate, "HELD", sections[clean])
    monkeypatch.setattr(doctrine_drift_gate, "GONE", sections[planted])
    assert doctrine_drift_gate.read() is False


@pytest.mark.feature("doctrine-document-coverage")
def test_the_fresh_command_detects_a_planted_document_coverage_omission(tmp_path: Path) -> None:
    from scripts.feature_checks import doctrine_drift_gate

    assert doctrine_drift_gate._checked(tmp_path, "ci.2", document=True) == (0, [])
    assert doctrine_drift_gate._checked(tmp_path, "ci.1", document=True) == (1, ["ci.2"])
