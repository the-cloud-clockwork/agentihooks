import subprocess
from typing import Any

import pytest

from scripts.packaging import automation_drill
from scripts.packaging.failover_evidence import EvidenceError
from scripts.swarm import fresh_proof

CHECK = "automation-only-failover"


@pytest.mark.feature("automation-only-failover")
def test_registered_check_grades_evidence_without_external_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: object, **kwargs: object) -> None:
        raise AssertionError("the check must grade stored evidence without starting a drill")

    monkeypatch.setattr(subprocess, "run", refused)
    assert CHECK in fresh_proof.CHECKS
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("automation-only-failover")
@pytest.mark.parametrize("stage", automation_drill.STAGES)
@pytest.mark.parametrize("worker", automation_drill.WORKERS)
def test_check_refuses_a_grader_that_accepts_a_worker(monkeypatch: pytest.MonkeyPatch, stage: str, worker: str) -> None:
    original = automation_drill.validate

    def permissive(record: dict[str, Any], worker_cap: int = 0) -> dict[str, str]:
        if any(row["stage"] == stage and row["selected"] == [worker] for row in record["stages"]):
            return {"automation": "passed", "live_login": "unproven"}
        return original(record, worker_cap)

    monkeypatch.setattr(automation_drill, "validate", permissive)
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.feature("automation-only-failover")
def test_check_refuses_a_grader_that_rejects_valid_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(record: dict[str, Any], worker_cap: int = 0) -> dict[str, str]:
        raise EvidenceError("valid automation evidence refused")

    monkeypatch.setattr(automation_drill, "validate", refused)
    assert fresh_proof.CHECKS[CHECK]() is False
