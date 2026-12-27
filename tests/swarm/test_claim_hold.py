from typing import Any

import pytest

from scripts.swarm import lab_capacity

LAB_NOW = 1_800_000_000_000


def lab(wait_s: float | None, at: int | None = None, name: str = "promotion") -> dict[str, Any]:
    import time

    entry = {"pending": 4, "running": 2, "predicted_wait_s": wait_s}
    read = int(time.time() * 1000) if at is None else at
    capacity = {"classes": {name: entry}, "slots": {"total": 2, "busy": 2, "free": 0}}
    return {"url": "http://lab", "at": read, "capacity": capacity, "error": "", "error_at": 0}


@pytest.mark.feature("doctor-lab-health")
def test_a_stale_failed_missing_or_unpredicted_lab_reading_reads_no_minutes_behind() -> None:
    assert lab_capacity.behind(lab(35 * 60, LAB_NOW - 600_000), LAB_NOW) == 35
    assert lab_capacity.behind(lab(35 * 60, LAB_NOW - 600_001), LAB_NOW) == 0
    assert lab_capacity.behind(None, LAB_NOW) == 0
    assert lab_capacity.behind({"url": "http://lab", "error": "refused", "error_at": LAB_NOW}, LAB_NOW) == 0
    assert lab_capacity.behind(lab(None, LAB_NOW), LAB_NOW) == 0
    assert lab_capacity.behind(lab(35 * 60, LAB_NOW, "pull_request"), LAB_NOW) == 0
    assert lab_capacity.behind(lab(35 * 60, LAB_NOW, "backfill"), LAB_NOW) == 0
    unread = {"capacity": lab(35 * 60)["capacity"]}
    assert lab_capacity.behind(unread, lab_capacity.FRESH_MS + 1) == 0
    assert [lab_capacity.behind(lab(wait, LAB_NOW), LAB_NOW) for wait in (None, -1.0, 0.0, 59.9, 1199.0)] == [
        0,
        0,
        0,
        0,
        19,
    ]


@pytest.mark.feature("doctor-lab-health")
def test_the_lab_threshold_reads_its_environment_variable() -> None:
    from scripts.swarm.health.findings import ENV, ci_behind_minutes

    assert ENV["ci_behind_minutes"] == "AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES"
    assert ci_behind_minutes({}) == 20
    assert ci_behind_minutes({"AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES": "45"}) == 45
    assert ci_behind_minutes({"AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES": "0"}) == 20
    assert ci_behind_minutes({"AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES": "1"}) == 1
