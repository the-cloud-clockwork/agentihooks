"""The fresh session check of a lost timer start answers no on a build that leaves the timer ready."""

from typing import Any

import pytest

from scripts.feature_checks import lost_timer_start
from scripts.scheduler.core import Scheduler
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("scheduler-lost-start")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["lost-timer-start"] is lost_timer_start.runs_again
    assert lost_timer_start.runs_again() is True


@pytest.mark.feature("scheduler-lost-start")
def test_the_check_fails_once_the_pass_leaves_a_timer_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    def nothing(document: dict[str, Any], now: float) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(Scheduler, "_start_left", staticmethod(nothing))
    assert lost_timer_start.runs_again() is False


@pytest.mark.feature("scheduler-lost-start")
def test_the_check_fails_once_an_install_writes_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    made = Scheduler.cron

    def twice(self: Scheduler, *, slot: Any = None, replace: bool = False, **given: Any) -> Any:
        entry = made(self, **given)
        if slot is not None:
            entry.timeout.connect(slot)
            entry.start()
        return entry

    monkeypatch.setattr(Scheduler, "cron", twice)
    assert lost_timer_start.runs_again() is False
