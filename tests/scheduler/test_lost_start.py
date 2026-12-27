"""A standing timer whose start a store outage swallowed: an install leaves one that runs, and the pass starts one left
ready."""

from contextlib import suppress
from importlib import import_module
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler import commands
from scripts.scheduler.core import PROCESS_OWNER, Entry, Scheduler
from scripts.scheduler.slots import InboxSlot
from scripts.storage.errors import StoreGone
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

SEAT = "session-proof"
LEFT = 60


class CutStore(RedisStateStore):
    """A state store that is gone after so many more writes; None keeps it up."""

    left: int | None = None

    def _write(self, key: str, value: bytes, revision: int | None, conflict: str) -> int:
        if self.left == 0:
            raise StoreGone("the test cut the store off")
        if self.left is not None:
            self.left -= 1
        return super()._write(key, value, revision, conflict)


@pytest.fixture
def state() -> CutStore:
    return CutStore(StoreDouble(), "scheduler")


@pytest.fixture
def scheduler(state: CutStore) -> Scheduler:
    return Scheduler(state, machine="proof")


def standing(scheduler: Scheduler, kind: str, owner: str = "operator", payload: str = "tick") -> Entry:
    """A cron due at 60 or an interval due at 60, made at 0 and connected, its start lost."""
    options: dict[str, Any] = {"expression": "* * * * *"} if kind == "cron" else {"every": 60}
    entry: Entry = getattr(scheduler, kind)(owner=owner, payload=payload, now=0, **options)
    entry.timeout.connect(InboxSlot(SEAT))
    return entry


def delivered(state: CutStore) -> list[str]:
    from scripts.inbox.store import InboxStore

    return [item.text for item in InboxStore(state.redis).pending_items(SEAT)]


@pytest.mark.feature("scheduler-lost-start")
@pytest.mark.parametrize("writes", range(4))
@pytest.mark.parametrize("module", ["timer", "reinstall"])
def test_a_store_lost_between_the_steps_of_an_install_leaves_one_running_timer(
    monkeypatch: pytest.MonkeyPatch, state: CutStore, scheduler: Scheduler, module: str, writes: int
) -> None:
    installer: Any = import_module(f"hooks.lifecycle.{module}")
    monkeypatch.setattr(installer, "_scheduler", lambda: scheduler)
    monkeypatch.setattr("scripts.scheduler.service.ensure_running", Mock(return_value=True))
    installer._schedule("/venv/bin/python", "/opt/agentihooks")
    state.left = writes
    installer._schedule("/new/bin/python", "/opt/agentihooks")
    state.left = None
    [entry_id] = installer.scheduled(scheduler)
    record = scheduler.get(entry_id).record
    assert record["state"] == "active"
    assert [slot["reference"] for slot in record["slots"]] == [f"hooks.lifecycle.{module}:sweep"]


@pytest.mark.feature("scheduler-lost-start")
@pytest.mark.parametrize("kind", ["cron", "interval"])
def test_a_due_standing_record_left_ready_is_started_by_the_next_pass(
    state: CutStore, scheduler: Scheduler, kind: str
) -> None:
    left = standing(scheduler, kind)
    now = 60 + LEFT
    assert scheduler.run_due(now=now) == 0
    assert (left.state, left.record["started_at"], left.record["due"]) == ("active", now, now + 60)
    assert scheduler.run_due(now=now + 60) == 1
    assert scheduler.run_due(now=now + 60) == 0
    assert delivered(state) == ["tick"]


@pytest.mark.feature("scheduler-lost-start")
@pytest.mark.parametrize("kind", ["cron", "interval"])
def test_a_record_left_ready_beside_its_running_twin_ends_and_runs_nothing(
    state: CutStore, scheduler: Scheduler, kind: str
) -> None:
    left, also_left, twin = (standing(scheduler, kind) for _ in range(3))
    twin.start(now=60 + LEFT)
    scheduler.run_due(now=60 + LEFT)
    assert (left.state, also_left.state, twin.state) == ("cancelled", "cancelled", "active")
    assert scheduler.run_due(now=120 + LEFT) == 1
    assert delivered(state) == ["tick"]


@pytest.mark.feature("scheduler-lost-start")
def test_of_two_equal_records_left_ready_one_runs_and_another_job_of_the_owner_runs_too(
    scheduler: Scheduler,
) -> None:
    pair = [standing(scheduler, "cron") for _ in range(2)]
    other = standing(scheduler, "cron", payload="another job")
    scheduler.run_due(now=60 + LEFT)
    assert sorted(entry.state for entry in pair) == ["active", "cancelled"]
    assert other.state == "active"


@pytest.mark.feature("scheduler-lost-start")
def test_a_record_ready_on_purpose_is_not_started(scheduler: Scheduler) -> None:
    process = standing(scheduler, "interval", owner=PROCESS_OWNER)
    once = scheduler.timer(owner="operator", payload="once", delay=60, now=0)
    once.timeout.connect(InboxSlot(SEAT))
    unconnected = scheduler.cron(owner="operator", payload="no slot", expression="* * * * *", now=0)
    assert scheduler.run_due(now=60 + LEFT) == 0
    assert {entry.state for entry in (process, once, unconnected)} == {"ready"}


@pytest.mark.feature("scheduler-lost-start")
def test_a_record_still_being_made_is_left_to_its_maker(scheduler: Scheduler) -> None:
    fresh = standing(scheduler, "cron")
    assert scheduler.run_due(now=59 + LEFT) == 0
    assert fresh.state == "ready"
    fresh.start(now=59 + LEFT)
    assert fresh.state == "active"


@pytest.mark.feature("scheduler-lost-start")
def test_a_cron_added_by_command_is_stored_running_in_one_write(state: CutStore, scheduler: Scheduler) -> None:
    state.left = 1
    added = commands.add_cron(scheduler, "operator", InboxSlot(SEAT), "tick", expression="* * * * *", now=0)
    assert (added["state"], added["due"], added["targets"]) == (
        "active",
        60,
        [{"kind": "inbox", "address": SEAT}],
    )
    with pytest.raises(StoreGone):
        commands.add_cron(scheduler, "operator", InboxSlot(SEAT), "lost", expression="* * * * *", now=0)
    state.left = None
    assert [record["payload"] for record in scheduler.records()] == ["tick"]


def add_once(scheduler: Scheduler, kind: str) -> dict[str, Any]:
    """Add by command, at 0, a one shot schedule due at 60."""
    seat = InboxSlot(SEAT)
    if kind == "stopwatch":
        return commands.start_stopwatch(scheduler, "operator", seat, "once", limit=60, now=0)
    when: dict[str, float] = {"delay": 60} if kind == "delay" else {"at": 60}
    return commands.add_timer(scheduler, "operator", seat, "once", now=0, **when)


@pytest.mark.feature("scheduler-lost-start")
@pytest.mark.parametrize("writes", range(3))
@pytest.mark.parametrize("kind", ["delay", "at", "stopwatch"])
def test_a_store_lost_while_a_one_shot_schedule_is_added_leaves_none_that_never_fires(
    state: CutStore, scheduler: Scheduler, kind: str, writes: int
) -> None:
    state.left = writes
    with suppress(StoreGone):
        add_once(scheduler, kind)
    state.left = None
    kept = min(writes, 1)
    assert [(row["state"], row["due"], len(row["slots"])) for row in scheduler.records()] == [("active", 60, 1)] * kept
    assert [scheduler.run_due(now=now) for now in (59, 60, 61)] == [0, kept, 0]
    assert delivered(state) == ["once"] * kept


@pytest.mark.feature("scheduler-lost-start")
@pytest.mark.parametrize("kind", ["delay", "at", "stopwatch"])
def test_a_one_shot_schedule_added_by_command_is_answered_running_after_one_write(
    state: CutStore, scheduler: Scheduler, kind: str
) -> None:
    state.left = 1
    added = add_once(scheduler, kind)
    assert (added["state"], added["due"], added["targets"]) == ("active", 60, [{"kind": "inbox", "address": SEAT}])
    assert state.left == 0
