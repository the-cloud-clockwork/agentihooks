import pytest

from scripts.feature_checks import plan_retention
from scripts.plans import retention
from scripts.swarm import fresh_proof


@pytest.mark.feature("plan-revision-keeps-slices")
def test_registered_check_passes() -> None:
    assert fresh_proof.CHECKS["plan-retention"] is plan_retention.keeps_slices
    assert fresh_proof.CHECKS["plan-retention"]()


@pytest.mark.feature("plan-revision-keeps-slices")
def test_registered_check_detects_a_missing_revision_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retention, "revision_refusal", lambda *args: "")
    assert fresh_proof.CHECKS["plan-retention"]() is False


@pytest.mark.feature("plan-revision-keeps-slices")
def test_registered_check_detects_a_missing_closure_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retention, "phase_refusal", lambda *args: "")
    assert fresh_proof.CHECKS["plan-retention"]() is False


@pytest.mark.feature("plan-revision-keeps-slices")
@pytest.mark.parametrize("seam", ["publication", "ingestion", "agent", "operator"])
def test_registered_check_detects_a_disconnected_write_guard(seam: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.plans import ingest
    from scripts.swarm_ledger import ledger, ledger_agent_ops, ledger_core

    module, name = {
        "publication": (ledger, "cmd_publish_plan"),
        "ingestion": (ingest, "ingest"),
        "agent": (ledger_agent_ops, "_set"),
        "operator": (ledger_core, "apply_changes"),
    }[seam]
    monkeypatch.setattr(module, name, lambda *args, **kwargs: None)
    assert fresh_proof.CHECKS["plan-retention"]() is False


@pytest.mark.feature("plan-read-section")
@pytest.mark.parametrize("seam", ["text", "names"])
def test_registered_check_detects_a_cited_section_nobody_can_read(seam: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.plans import sections

    monkeypatch.setattr(sections, seam, lambda *args: "")
    assert fresh_proof.CHECKS["plan-retention"]() is False
