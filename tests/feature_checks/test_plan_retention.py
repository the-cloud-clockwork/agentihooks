import pytest

from scripts.plans import retention
from scripts.swarm import fresh_proof


@pytest.mark.feature("plan-revision-keeps-slices")
def test_registered_check_passes() -> None:
    assert fresh_proof.CHECKS["plan-retention"]()


@pytest.mark.feature("plan-revision-keeps-slices")
def test_registered_check_detects_a_missing_revision_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retention, "revision_refusal", lambda *args: "")
    assert fresh_proof.CHECKS["plan-retention"]() is False


@pytest.mark.feature("plan-revision-keeps-slices")
def test_registered_check_detects_a_missing_closure_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retention, "phase_refusal", lambda *args: "")
    assert fresh_proof.CHECKS["plan-retention"]() is False
