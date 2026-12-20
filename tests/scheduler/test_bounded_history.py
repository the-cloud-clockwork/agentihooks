from collections.abc import Iterator
from unittest.mock import patch

import pytest

from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.scheduler.core import Scheduler

pytestmark = pytest.mark.feature("scheduler-bounded-history")


@pytest.fixture
def scheduler() -> Iterator[Scheduler]:
    bus = open_bus(BusConfig())
    try:
        yield Scheduler(bus.state("scheduler"), machine="headed")
    finally:
        bus.close()


def finished(scheduler: Scheduler, count: int) -> None:
    for _ in range(count):
        timer = scheduler.timer(owner="process", payload="old wait", delay=1, now=0)
        scheduler.update(timer.id, lambda row: row.update(state="fired"))


@pytest.mark.feature("scheduler-bounded-history")
def test_abandoned_only_history_is_reaped_without_new_work(scheduler: Scheduler) -> None:
    with patch("scripts.scheduler.core.time.time", return_value=0):
        finished(scheduler, 32)
    assert len(scheduler.records()) == 32
    scheduler.run_due(now=10_000)
    assert scheduler.records() == []


@pytest.mark.feature("scheduler-bounded-history")
def test_new_timer_prunes_abandoned_history_and_preserves_live_work(scheduler: Scheduler) -> None:
    with patch("scripts.scheduler.core.time.time", return_value=0):
        finished(scheduler, 32)
        active = scheduler.interval(owner="operator", payload="keep", every=60, now=0)
        active.start(now=0)
    with patch("scripts.scheduler.core.time.time", return_value=10_000):
        current = scheduler.timer(owner="process", payload="new wait", delay=1)
    assert {row["id"] for row in scheduler.records()} == {active.id, current.id}
    assert active.state == "active"


@pytest.mark.feature("scheduler-bounded-history")
def test_stopwatch_and_cron_prune_against_the_creation_time_they_are_given(scheduler: Scheduler) -> None:
    with patch("scripts.scheduler.core.time.time", return_value=0):
        finished(scheduler, 4)
    stopwatch = scheduler.stopwatch(owner="operator", payload="lap", limit=60, now=10_000)
    assert [row["id"] for row in scheduler.records()] == [stopwatch.id]
    with patch("scripts.scheduler.core.time.time", return_value=0):
        finished(scheduler, 4)
    cron = scheduler.cron(owner="operator", payload="tick", expression="* * * * *", now=10_000)
    assert {row["id"] for row in scheduler.records()} == {stopwatch.id, cron.id}


@pytest.mark.feature("scheduler-finished-rows")
@pytest.mark.parametrize("operation", ["insert", "idle"])
def test_finished_rows_leave_no_payload_for_any_owner(scheduler: Scheduler, operation: str) -> None:
    from scripts.scheduler.core import ABANDONED_S

    marker = "expired-job-" * 1024
    first = scheduler.timer(owner="agentihooks-gc", payload=marker, delay=1, now=0)
    second = scheduler.timer(owner="agentihooks-gc", payload=marker, delay=1, now=0)
    stopped = scheduler.stopwatch(owner="operator", payload=marker, limit=1, now=0)
    scheduler.update(first.id, lambda row: row.update(state="fired"))
    second.cancel()
    stopped.stop(now=1)
    recent = scheduler.timer(owner="operator", payload="recent", delay=2, now=0)
    recent.cancel()
    ready = scheduler.timer(owner="operator", payload="open", delay=1, now=0)
    if operation == "insert":
        scheduler.change(lambda document: document["retired"].__setitem__(second.id, True))
    key = scheduler.name("entries")
    before = scheduler.state.get(key)
    assert before is not None and before.value.count(marker.encode()) == 3
    if operation == "insert":
        scheduler.timer(owner="process", payload="next", delay=1, now=ABANDONED_S + 1)
    else:
        assert scheduler.run_due(now=ABANDONED_S + 1) == 0
    after = scheduler.state.get(key)
    assert after is not None and marker.encode() not in after.value
    assert len(before.value) - len(after.value) >= 3 * len(marker)
    for old in (first, second, stopped):
        assert old.id.encode() not in after.value
    assert recent.state == "cancelled"
    assert ready.state == "ready"


@pytest.mark.feature("scheduler-finished-rows")
def test_a_finished_stopwatch_can_be_read_until_the_age_limit(scheduler: Scheduler) -> None:
    from scripts.scheduler import commands
    from scripts.scheduler.core import ABANDONED_S

    watch = scheduler.stopwatch(owner="operator", payload="measure", limit=20, now=0)
    watch.start(now=0)
    watch.stop(now=7)
    scheduler.run_due(now=ABANDONED_S + 19)
    assert commands.show_stopwatch(scheduler, watch.id)["elapsed"] == 7
    scheduler.run_due(now=ABANDONED_S + 20)
    with pytest.raises(commands.CommandError, match="no stopwatch"):
        commands.show_stopwatch(scheduler, watch.id)
