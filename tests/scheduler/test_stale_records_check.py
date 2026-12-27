from typing import Any

import pytest

from scripts.feature_checks.registered import scheduler_stale_records_go
from scripts.scheduler import core
from scripts.scheduler.lease import Lease
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
NAME = "scheduler-stale-records-go"


@pytest.mark.feature("scheduler-finished-rows")
def test_stale_records_check_is_registered_and_passes() -> None:
    assert NAME in fresh_proof.CHECKS
    assert fresh_proof.CHECKS[NAME] is scheduler_stale_records_go.check
    assert fresh_proof.CHECKS[NAME]()


@pytest.mark.feature("scheduler-finished-rows")
@pytest.mark.parametrize("broken", ["cancellation", "retirement", "active"])
def test_stale_records_check_detects_each_repaired_regression(monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    assert NAME in fresh_proof.CHECKS
    if broken == "cancellation":
        deliver = core.Scheduler._deliver

        def overwrite_cancelled(self: core.Scheduler, entry_id: str, now: float, lease: Lease) -> None:
            if self.get(entry_id).record.get("pending") is None:
                self.update(entry_id, lambda row: row.update(state="stale"), lease=lease)
            else:
                deliver(self, entry_id, now, lease)

        monkeypatch.setattr(core.Scheduler, "_deliver", overwrite_cancelled)
    elif broken == "retirement":
        monkeypatch.setattr(core, "FINISHED", tuple(state for state in core.FINISHED if state != "stale"))
    else:
        abandoned = core.abandoned

        def retire_active(entry: dict[str, Any], now: float) -> bool:
            return entry["state"] == "active" or abandoned(entry, now)

        monkeypatch.setattr(core, "abandoned", retire_active)
    assert not fresh_proof.CHECKS[NAME]()
