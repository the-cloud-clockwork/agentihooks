"""A store that goes away while one of the four makers of a standing timer writes leaves a timer that runs and calls
its target."""

import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events.bus import StateEntry
from scripts.events.redis_state import RedisStateStore
from scripts.host_guard import sync
from scripts.routing import login_schedule
from scripts.scheduler import lease, service
from scripts.scheduler.core import OPEN, Scheduler
from scripts.storage.errors import StoreGone
from scripts.swarm import scheduled_tick
from scripts.swarm_v2.herdr import operator_setup
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 27, 2, 0, 40, tzinfo=UTC).timestamp()
GUARD = "scripts.host_guard.sync:tick"
LOGIN = "scripts.routing.login_schedule:fire"
TICK = "scripts.swarm.scheduled_tick:fire"
REFRESH = "scripts.swarm_v2.herdr.operator_setup:refresh"
SYNC = "scripts.swarm_v2.herdr.operator_setup:sync"
WATCH = "scripts.swarm_v2.herdr.operator_setup:watch"
DUE = {
    "guard": {GUARD: 60},
    "login": {LOGIN: 20 * 60 + 20},
    "tick": {TICK: 20},
    "terminal": {REFRESH: 900, SYNC: 15, WATCH: 120},
}


class Outage(RedisStateStore):
    """A state store that is gone right after so many more writes of the schedules; None keeps it up."""

    left: int | None = None

    def get(self, key: str) -> StateEntry | None:
        if self.left == 0:
            raise StoreGone("the test cut the store off")
        return super().get(key)

    def _write(self, key: str, value: bytes, revision: int | None, conflict: str) -> int:
        if self.left == 0:
            raise StoreGone("the test cut the store off")
        written = super()._write(key, value, revision, conflict)
        if self.left is not None and key.endswith("entries"):
            self.left -= 1
        return written


@pytest.fixture
def state() -> Outage:
    return Outage(StoreDouble(), "scheduler")


@pytest.fixture
def scheduler(state: Outage, monkeypatch: pytest.MonkeyPatch) -> Scheduler:
    found = Scheduler(state, machine="proof")
    monkeypatch.setattr(sync, "_scheduler", lambda: found)
    monkeypatch.setattr(login_schedule, "Scheduler", lambda: found)
    monkeypatch.setattr(service, "ensure_running", Mock(return_value=True))
    monkeypatch.setattr(lease, "LEASE_SECONDS", 0)
    return found


@pytest.fixture
def make(scheduler: Scheduler, tmp_path: Path) -> Callable[[str], None]:
    """Run one maker as an install does that no longer finds the timer an earlier one recorded."""

    def run(maker: str) -> None:
        scheduler.put("swarm-tick", "")
        operator_setup.Placement(tmp_path / operator_setup.FOLDER).schedule.unlink(missing_ok=True)
        makers: dict[str, Callable[[], object]] = {
            "guard": lambda: sync.install(tmp_path, enable=True),
            "login": login_schedule.reconcile,
            "tick": lambda: scheduled_tick.ensure(scheduler),
            "terminal": lambda: operator_setup.schedule(tmp_path, scheduler),
        }
        makers[maker]()

    return run


def targets(scheduler: Scheduler) -> list[str]:
    """The target of each open timer; every one of them runs and calls exactly one."""
    rows: list[dict[str, Any]] = [row for row in scheduler.records() if row["state"] in OPEN]
    assert [(row["state"], len(row["slots"])) for row in rows] == [("active", 1)] * len(rows)
    return sorted(row["slots"][0]["reference"] for row in rows)


def cut_after(state: Outage, writes: int, run: Callable[[], None]) -> None:
    state.left = writes
    with suppress(StoreGone):
        run()
    assert state.left < max(writes, 1)
    state.left = None


@pytest.mark.feature("standing-timer-one-write")
@pytest.mark.parametrize("writes", [1, 2])
@pytest.mark.parametrize("maker", DUE)
def test_a_store_lost_while_a_maker_writes_leaves_no_timer_that_calls_nobody(
    state: Outage, scheduler: Scheduler, make: Callable[[str], None], maker: str, writes: int
) -> None:
    cut_after(state, writes, lambda: make(maker))
    found = targets(scheduler)
    assert found and len(found) == len(set(found)) and set(found) <= set(DUE[maker])
    make(maker)
    assert targets(scheduler) == sorted(DUE[maker])


@pytest.mark.feature("standing-timer-one-write")
@pytest.mark.parametrize("home", ["guard", "terminal"])
def test_making_the_timers_of_one_home_again_leaves_those_of_another(
    scheduler: Scheduler, make: Callable[[str], None], tmp_path: Path, home: str
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    if home == "guard":
        sync.install(other, enable=True)
    else:
        operator_setup.schedule(other, scheduler)
    kept = {row["id"] for row in scheduler.records()}
    make(home)
    make(home)
    assert targets(scheduler) == sorted([*DUE[home], *DUE[home]])
    assert kept <= {row["id"] for row in scheduler.records() if row["state"] == "active"}


@pytest.mark.feature("standing-timer-one-write")
@pytest.mark.parametrize("writes", [0, 1, 2])
@pytest.mark.parametrize("maker", DUE)
def test_a_store_lost_while_a_maker_replaces_its_timer_leaves_one_running_timer_of_each(
    state: Outage, scheduler: Scheduler, make: Callable[[str], None], maker: str, writes: int
) -> None:
    make(maker)
    cut_after(state, writes, lambda: make(maker))
    assert targets(scheduler) == sorted(DUE[maker])
    make(maker)
    assert targets(scheduler) == sorted(DUE[maker])


@pytest.mark.feature("standing-timer-one-write")
@pytest.mark.parametrize("maker", DUE)
def test_each_timer_made_again_is_due_at_its_usual_time_and_calls_its_target_once(
    scheduler: Scheduler, make: Callable[[str], None], monkeypatch: pytest.MonkeyPatch, maker: str
) -> None:
    monkeypatch.setattr(time, "time", lambda: NOW)
    monkeypatch.setattr(lease, "LEASE_SECONDS", 90)
    make(maker)
    make(maker)
    due = {row["slots"][0]["reference"]: row["due"] - NOW for row in scheduler.records() if row["state"] == "active"}
    assert due == DUE[maker]
    called = {target: Mock() for target in due}
    for target, spy in called.items():
        module, name = target.split(":")
        monkeypatch.setattr(import_module(module), name, spy)
    at = NOW + max(due.values())
    assert (scheduler.run_due(now=at), scheduler.run_due(now=at)) == (len(due), 0)
    assert [spy.call_count for spy in called.values()] == [1] * len(due)
