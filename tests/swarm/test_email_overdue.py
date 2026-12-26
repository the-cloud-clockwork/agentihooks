"""A progress email that did not go out gives the front door master one inbox item, on the computer that sends it."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.inbox.store import InboxStore
from scripts.scheduler.core import Scheduler
from scripts.swarm import progress_email, seat_crons
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT, SLAVE = "master@sw", "slave@sw"


def at(clock: str) -> float:
    return datetime.fromisoformat(f"2026-12-{clock}:00").replace(tzinfo=UTC).timestamp()


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.fixture
def host(redis: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Scheduler:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(seat_crons, "EMAIL_READ", {}, raising=False)
    store = RedisStore(redis)
    store.create(SwarmConfig(SLUG, "/dev/repo", 2, 1))
    for lane, name, seat in (("master", "sw-master-1", FRONT), ("slave", "sw-slave-1", SLAVE)):
        store.put_agent(SLUG, AgentRecord(name, lane, lane, pane_id="p", seat=seat, state="working"))
        store.seats.occupy(seat, name, 1)
    on = Scheduler(RedisStateStore(redis, "scheduler"), machine="workstation")
    on.change(lambda kept: kept.update({seat_crons.SERVED: {SLUG: True}}))
    return on


def email(home: Path, sent: str = "2026-12-24T19:44:40Z", **state: Any) -> Path:
    folder = home / ".swarm-progress-notification-email" / "repo"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "state.json").write_text(json.dumps({"enabled": True, "cadence_hours": 4, **state}))
    (folder / "history.json").write_text(json.dumps({"last_sent": sent}))
    return folder


def alarms(redis: Any, seat: str = FRONT) -> list[str]:
    return [item.text for item in InboxStore(redis).inbox(seat)]


@pytest.mark.feature("slave-mail-flood")
def test_an_email_overdue_by_thirty_minutes_reaches_the_front_door_master_once(
    redis: Any, host: Scheduler, tmp_path: Path
) -> None:
    email(tmp_path)
    seat_crons.serve(host, now=at("25T00:12"))
    assert alarms(redis) == []

    for clock in ("25T00:13", "25T00:14", "25T06:00"):
        seat_crons.serve(host, now=at(clock))

    [text] = alarms(redis)
    assert "2026-12-24 23:43 UTC" in text
    assert alarms(redis, SLAVE) == []


@pytest.mark.feature("slave-mail-flood")
def test_each_missed_email_raises_its_own_item(redis: Any, host: Scheduler, tmp_path: Path) -> None:
    email(tmp_path)
    seat_crons.serve(host, now=at("25T00:13"))
    email(tmp_path, "2026-12-25T00:44:40Z")
    seat_crons.serve(host, now=at("25T05:12"))
    assert len(alarms(redis)) == 1
    seat_crons.serve(host, now=at("25T05:13"))
    assert len(alarms(redis)) == 2


@pytest.mark.feature("slave-mail-flood")
def test_an_email_never_sent_counts_from_the_time_it_was_set_up(redis: Any, host: Scheduler, tmp_path: Path) -> None:
    folder = email(tmp_path, "")
    os.utime(folder / "state.json", (at("24T19:28"), at("24T19:28")))
    seat_crons.serve(host, now=at("24T20:12"))
    assert alarms(redis) == []
    seat_crons.serve(host, now=at("24T20:13"))
    assert len(alarms(redis)) == 1


@pytest.mark.feature("slave-mail-flood")
@pytest.mark.parametrize("state", [{"enabled": False}, {"cadence_hours": None}, {"cadence_hours": "soon"}])
def test_an_email_that_is_off_raises_nothing(
    redis: Any, host: Scheduler, tmp_path: Path, state: dict[str, Any]
) -> None:
    email(tmp_path, **state)
    seat_crons.serve(host, now=at("25T09:00"))
    assert alarms(redis) == []


@pytest.mark.feature("slave-mail-flood")
def test_a_computer_without_the_email_files_and_a_stopped_swarm_raise_nothing(
    redis: Any, host: Scheduler, tmp_path: Path
) -> None:
    seat_crons.serve(host, now=at("25T09:00"))
    email(tmp_path)
    RedisStore(redis).update(SLUG, state="stopped")
    seat_crons.serve(host, now=at("25T10:00"))
    assert alarms(redis) == []


@pytest.mark.feature("slave-mail-flood")
def test_the_email_state_is_read_once_a_minute(
    host: Scheduler, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    email(tmp_path)
    reads: list[float] = []

    def counted(record: progress_email.Record | None, now: float) -> None:
        reads.append(now)

    monkeypatch.setattr(seat_crons, "missed_check", counted)
    start = at("24T20:00")
    for second in range(120):
        seat_crons.serve(host, now=start + second)
    assert reads == [start, start + 60]


@pytest.mark.feature("progress-email-doc-copy")
def test_the_front_door_master_is_asked_for_a_copy_fifteen_minutes_before_the_email_goes_out(
    redis: Any, host: Scheduler, tmp_path: Path
) -> None:
    email(tmp_path)
    for clock in ("24T22:58", "24T23:12", "24T23:27"):
        seat_crons.serve(host, now=at(clock))
    assert alarms(redis) == []

    for clock in ("24T23:28", "24T23:29", "24T23:42"):
        seat_crons.serve(host, now=at(clock))

    [text] = alarms(redis)
    assert "23:43 UTC" in text and "collect.py with --save" in text and "repo" in text
    assert alarms(redis, SLAVE) == []


@pytest.mark.feature("progress-email-doc-copy")
def test_each_email_asks_for_its_own_copy_once(redis: Any, host: Scheduler, tmp_path: Path) -> None:
    email(tmp_path)
    for clock in ("24T23:28", "24T23:58"):
        seat_crons.serve(host, now=at(clock))
    email(tmp_path, "2026-12-25T00:14:40Z")
    for clock in ("25T03:57", "25T03:58"):
        seat_crons.serve(host, now=at(clock))
    assert ["04:13 UTC" in text for text in alarms(redis)] == [False, True]


@pytest.mark.feature("progress-email-doc-copy")
def test_an_email_that_is_off_or_of_a_stopped_swarm_asks_for_no_copy(
    redis: Any, host: Scheduler, tmp_path: Path
) -> None:
    email(tmp_path, enabled=False)
    seat_crons.serve(host, now=at("24T23:28"))
    email(tmp_path)
    RedisStore(redis).update(SLUG, state="stopped")
    seat_crons.serve(host, now=at("24T23:30"))
    assert alarms(redis) == []
