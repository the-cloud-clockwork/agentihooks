from copy import deepcopy
from typing import Any

import pytest

from scripts.packaging.failover_evidence import EvidenceError, grade, inventory


def transcript() -> dict[str, Any]:
    rows = [
        {
            "duty": duty,
            "status": "unproven",
            "host": "vm",
            "source": "fixture",
            "command": "independent host probe",
            "output": "live observation required",
            "at": 1.0,
            "details": {},
        }
        for duty in inventory()
    ]
    return {"scenario": "silence", "lease_seconds": 30.0, "launch_seconds": 10.0, "elapsed": 1.0, "rows": rows}


def row(record: dict[str, Any], duty: str) -> dict[str, Any]:
    return next(value for value in record["rows"] if value["duty"] == duty)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_complete_checklist_retains_unproven_live_boundaries() -> None:
    record = transcript()
    result = grade(record)
    assert result["accepted"] is False
    assert result["unproven"] == sorted(inventory())
    assert len([name for name in inventory() if name.startswith("cron:")]) == 9
    assert {"service:brain", "service:serena", "merge", "master:master-2"} <= set(inventory())
    with pytest.raises(EvidenceError, match="unproven"):
        grade(record, live=True)


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("change", ["missing", "duplicate", "unknown"])
def test_incomplete_or_ambiguous_checklist_fails(change: str) -> None:
    record = transcript()
    if change == "missing":
        record["rows"].pop()
    elif change == "duplicate":
        record["rows"].append(deepcopy(record["rows"][0]))
    else:
        record["rows"][0]["duty"] = "undeclared"
    with pytest.raises(EvidenceError, match="inventory"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("service", ["brain", "serena"])
def test_fixture_offered_as_live_service_is_refused(service: str) -> None:
    record = transcript()
    row(record, f"service:{service}").update(status="passed")
    with pytest.raises(EvidenceError, match="fixture.*live"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_local_path_receipt_cannot_pass_after_workstation_loss() -> None:
    record = transcript()
    row(record, "payloads").update(
        status="passed", source="observed", details={"path": "/workstation/payload", "receipt": "completed"}
    )
    with pytest.raises(EvidenceError, match="workstation"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_stale_dispatch_receipt_is_refused() -> None:
    record = transcript()
    row(record, "scheduler").update(
        status="passed", source="observed", details={"holder": "old", "dispatch_token": "old", "current_token": "new"}
    )
    with pytest.raises(EvidenceError, match="stale lease"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_cron_listing_cannot_substitute_for_payload_receipt() -> None:
    record = transcript()
    row(record, "cron:progress-email").update(status="passed", source="observed", details={"occurrence": "due"})
    with pytest.raises(EvidenceError, match="receipt"):
        grade(record)


@pytest.mark.feature("workstation-failover-independent-drill")
def test_recovery_budget_is_enforced() -> None:
    record = transcript()
    record["elapsed"] = record["lease_seconds"] + record["launch_seconds"] + 1
    with pytest.raises(EvidenceError, match="budget"):
        grade(record)
