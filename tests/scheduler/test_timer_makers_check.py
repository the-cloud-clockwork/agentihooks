"""The fresh session check of the four timer makers answers no on a build that connects a target after the write."""

from typing import Any

import pytest

from scripts.feature_checks import timer_makers_one_write
from scripts.scheduler.core import Scheduler
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("standing-timer-one-write")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["timer-makers-one-write"] is timer_makers_one_write.written_at_once
    assert timer_makers_one_write.written_at_once() is True


@pytest.mark.feature("standing-timer-one-write")
@pytest.mark.parametrize("kind", ["cron", "interval"])
def test_the_check_fails_once_a_maker_connects_its_target_later(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    made = getattr(Scheduler, kind)

    def twice(self: Scheduler, *, slot: Any = None, replace: Any = False, **given: Any) -> Any:
        entry = made(self, **given)
        if slot is not None:
            entry.timeout.connect(slot)
            entry.start()
        return entry

    monkeypatch.setattr(Scheduler, kind, twice)
    assert timer_makers_one_write.written_at_once() is False
