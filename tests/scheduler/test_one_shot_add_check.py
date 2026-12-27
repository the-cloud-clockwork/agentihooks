"""The fresh session check of the one shot adds answers no on a build that connects a target after the write."""

from typing import Any

import pytest

from scripts.feature_checks import one_shot_add_one_write
from scripts.scheduler.core import Scheduler, Signal
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("scheduler-lost-start")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["one-shot-add-one-write"] is one_shot_add_one_write.written_at_once
    assert one_shot_add_one_write.written_at_once() is True


@pytest.mark.feature("scheduler-lost-start")
@pytest.mark.parametrize("kind", ["timer", "stopwatch"])
def test_the_check_fails_once_an_add_connects_its_target_later(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    made = getattr(Scheduler, kind)

    def twice(self: Scheduler, *, slot: Any, **given: Any) -> Any:
        entry = made(self, **given)
        Signal(self, entry.id, entry.record["signal"]).connect(slot)
        entry.start(now=0)
        return entry

    monkeypatch.setattr(Scheduler, kind, twice)
    assert one_shot_add_one_write.written_at_once() is False
