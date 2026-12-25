"""The progress email does not hang on one slave: a cron of the host that holds its state tells the front door master
once a round that it is more than half an hour late."""

import json
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.inbox.store import InboxStore, Item
from scripts.scheduler import commands
from scripts.scheduler.core import Scheduler
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG, FRONT, SECOND, SLAVE = "sw", "master@sw", "master-2@sw", "slave@sw"
MINUTE, HOUR = 60, 3600
World = tuple[Any, Scheduler, Path]


def sent(folder: Path, at: float) -> None:
    stamp = datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    (folder / "history.json").write_text(json.dumps({"last_sent": stamp, "left": 3, "reported_commits": []}))


def turned(folder: Path, enabled: bool = True) -> None:
    (folder / "state.json").write_text(json.dumps({"enabled": enabled, "cadence_hours": 4.0 if enabled else None}))


@pytest.fixture
def last() -> int:
    return int(time.time())


@pytest.fixture
def world(tmp_path: Path, last: int) -> World:
    """A running swarm of two masters and a slave, and a host whose email went out at last and that watches it."""
    from scripts.swarm import email_watch
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig(SLUG, "/work/repo", 1, 0))
    for seat, name, lane in (
        (FRONT, "sw-master-1", "master"),
        (SECOND, "sw-master-2", "master"),
        (SLAVE, "s1", "slave"),
    ):
        store.put_agent(SLUG, AgentRecord(name, lane, lane, seat=seat, state="working"))
        store.seats.occupy(seat, name, at=1)
    turned(tmp_path)
    sent(tmp_path, last)
    host = Scheduler(RedisStateStore(redis, "scheduler"), machine="workstation")
    email_watch.keep(host, SLUG, tmp_path / "state.json")
    return redis, host, tmp_path


def told(redis: Any) -> list[Item]:
    """Every item of the watch, open or closed, at the front door seat; no other seat ever holds one."""
    inbox = InboxStore(redis)
    assert [inbox.inbox(seat) for seat in (SECOND, SLAVE)] == [[], []]
    return inbox.inbox(FRONT)


@pytest.mark.feature("progress-email-watch")
def test_the_front_door_master_is_told_once_after_thirty_minutes(world: World, last: int) -> None:
    redis, host, folder = world
    host.run_due(now=last + 4 * HOUR + 29 * MINUTE)
    assert told(redis) == []
    host.run_due(now=last + 4 * HOUR + 31 * MINUTE)
    [item] = told(redis)
    assert (item.address, item.fyi) == (FRONT, False)
    assert "swarm-progress-notification-email" in item.text
    assert str(folder) in item.text
    for minutes in range(36, 150, 5):
        host.run_due(now=last + 4 * HOUR + minutes * MINUTE)
    assert [found.id for found in told(redis)] == [item.id]


@pytest.mark.feature("progress-email-watch")
def test_a_round_whose_item_the_master_closed_is_not_told_again_and_the_next_missed_round_is(
    world: World, last: int
) -> None:
    redis, host, _ = world
    host.run_due(now=last + 5 * HOUR)
    [item] = told(redis)
    InboxStore(redis).close(item.id, "sw-master-1", "done", "sent it")
    host.run_due(now=last + 6 * HOUR)
    host.run_due(now=last + 8 * HOUR + 29 * MINUTE)
    assert len(told(redis)) == 1
    host.run_due(now=last + 8 * HOUR + 31 * MINUTE)
    assert len(told(redis)) == 2


@pytest.mark.feature("progress-email-watch")
def test_nobody_is_told_when_the_email_was_sent(world: World, last: int) -> None:
    redis, host, folder = world
    sent(folder, last + 4 * HOUR + 10 * MINUTE)
    host.run_due(now=last + 5 * HOUR)
    host.run_due(now=last + 8 * HOUR + 35 * MINUTE)
    assert told(redis) == []
    host.run_due(now=last + 8 * HOUR + 45 * MINUTE)
    assert len(told(redis)) == 1


def off(redis: Any, folder: Path) -> None:
    turned(folder, enabled=False)


def forgotten(redis: Any, folder: Path) -> None:
    (folder / "state.json").unlink()


def stopped(redis: Any, folder: Path) -> None:
    RedisStore(redis).update(SLUG, state="stopped")


def removed(redis: Any, folder: Path) -> None:
    from scripts.swarm.store import PREFIX

    redis.srem(f"{PREFIX}:index", SLUG)


@pytest.mark.feature("progress-email-watch")
@pytest.mark.parametrize("change", [off, forgotten, stopped, removed])
def test_nobody_is_told_when_the_email_is_off_or_the_swarm_has_ended(
    world: World, last: int, change: Callable[[Any, Path], None]
) -> None:
    redis, host, folder = world
    change(redis, folder)
    host.run_due(now=last + 9 * HOUR)
    assert told(redis) == []


@pytest.mark.feature("progress-email-watch")
def test_an_email_never_sent_is_late_from_the_moment_it_was_turned_on(world: World, last: int) -> None:
    redis, host, folder = world
    (folder / "history.json").unlink()
    os.utime(folder / "state.json", (last, last))
    host.run_due(now=last + 4 * HOUR + 29 * MINUTE)
    assert told(redis) == []
    host.run_due(now=last + 4 * HOUR + 31 * MINUTE)
    assert len(told(redis)) == 1


@pytest.mark.feature("progress-email-watch")
def test_a_history_caught_half_written_is_read_at_the_next_check(
    world: World, last: int, capsys: pytest.CaptureFixture[str]
) -> None:
    redis, host, folder = world
    whole = (folder / "history.json").read_text()
    (folder / "history.json").write_text(whole[:20])
    host.run_due(now=last + 5 * HOUR)
    assert told(redis) == []
    assert "progress email watch of sw read nothing" in capsys.readouterr().err
    (folder / "history.json").write_text(whole)
    host.run_due(now=last + 5 * HOUR + 5 * MINUTE)
    assert len(told(redis)) == 1


def watches(host: Scheduler) -> dict[str, tuple[str, str]]:
    """The id and the email state of the one watch the host keeps for each swarm."""
    rows = [(view["id"], json.loads(view["payload"])) for view in commands.entries(host, "cron")]
    found = {payload["slug"]: (entry_id, payload["state"]) for entry_id, payload in rows}
    assert len(found) == len(rows)
    return found


@pytest.mark.feature("progress-email-watch")
def test_a_host_keeps_one_watch_a_swarm_and_drops_it_when_none_is_wanted(world: World) -> None:
    from scripts.swarm import email_watch

    _, host, folder = world
    state, moved = folder / "state.json", folder / "moved" / "state.json"
    email_watch.keep(host, "other-swarm", state)
    first = watches(host)
    assert {slug: path for slug, (_, path) in first.items()} == {SLUG: str(state), "other-swarm": str(state)}
    email_watch.keep(host, SLUG, state)
    assert watches(host) == first
    email_watch.keep(host, SLUG, moved)
    assert (watches(host)[SLUG][1], watches(host)["other-swarm"]) == (str(moved), first["other-swarm"])
    email_watch.keep(host, SLUG, None)
    assert watches(host) == {"other-swarm": first["other-swarm"]}
