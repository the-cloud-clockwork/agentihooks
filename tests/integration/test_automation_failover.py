import copy
from typing import Any

import pytest

from scripts.packaging import failover_drill

STAGES = ("recovery", "spare", "no-preference", "headless", "no-preference-headless", "launch", "forced")


def evidence() -> dict[str, Any]:
    return {
        "isolation": {"workstation": "killed and disconnected", "writable_mounts": [], "shared": ["cluster", "nats"]},
        "workers": ["worker-one", "worker-two"],
        "stages": [
            {"stage": stage, "selected": ["automation"], "workers": ["worker-one", "worker-two"]} for stage in STAGES
        ],
        "unavailable": {"selected": [], "reason": "no live hive takes master"},
        "successors": [{"hive": "automation", "seat": "master@proof-failover", "execution": "new"}],
        "repeat": [],
    }


@pytest.mark.feature("automation-only-failover")
def test_automation_choices_are_required_in_every_fallback_stage() -> None:
    from scripts.packaging.automation_drill import validate

    assert validate(evidence())["automation"] == "passed"


@pytest.mark.feature("automation-only-failover")
@pytest.mark.parametrize(
    "fault",
    ["worker-one", "worker-two", "missing-stage", "duplicate-choice", "duplicate-execution", "repeat", "unavailable"],
)
def test_a_worker_or_duplicate_or_missing_stage_cannot_pass(fault: str) -> None:
    from scripts.packaging.automation_drill import validate

    from scripts.packaging.failover_evidence import EvidenceError

    record = copy.deepcopy(evidence())
    if fault.startswith("worker-"):
        record["stages"][0]["selected"] = [fault]
    elif fault == "missing-stage":
        record["stages"].pop()
    elif fault == "duplicate-choice":
        record["stages"][0]["selected"].append("automation")
    elif fault == "duplicate-execution":
        record["successors"].append(record["successors"][0])
    elif fault == "repeat":
        record["repeat"] = ["moved again"]
    else:
        record["unavailable"]["selected"] = ["worker-one"]
    with pytest.raises(EvidenceError):
        validate(record)


@pytest.mark.feature("automation-only-failover")
def test_the_github_drill_runs_the_automation_proof() -> None:
    assert callable(getattr(failover_drill, "automation_proof", None))
