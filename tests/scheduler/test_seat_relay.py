"""A host runner moves its seat crons into the swarm's seat cron document before it claims them, so the host document,
the host's backup pass and the tick deliver each due slot once; a cron aimed elsewhere stays and fires on the host, and
a dead pod's document is never read."""

from pathlib import Path
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.inbox.store import InboxStore
from scripts.scheduler import commands
from scripts.scheduler.core import Scheduler
from scripts.scheduler.slots import CallableSlot, InboxSlot
from scripts.swarm import seat_crons
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
SEAT = "master@sw"
OWNER = "master@323133-1602"
EVERY_TEN = "*/10 * * * *"
T0 = 1_800_000_000.0
CALLED: list[str] = []


def sweep(event: dict[str, Any], delivery_id: str, state: Any) -> None:
    CALLED.append(delivery_id)


def _world() -> tuple[Any, RedisStore, Scheduler]:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    store = RedisStore(redis)
    store.create(SwarmConfig(SLUG, "/repo", 2, 1))
    return redis, store, Scheduler(RedisStateStore(redis, "scheduler"), machine="workstation")


def _texts(redis: Any) -> list[str]:
    return [item.text for item in InboxStore(redis).inbox(SEAT)]


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_relayed_seat_cron_is_delivered_once_per_slot_and_callables_and_dead_pods_stay_put() -> None:
    redis, store, host = _world()
    dead = Scheduler(RedisStateStore(redis, "scheduler"), machine="hive-pod-gone")
    CALLED.clear()
    check = commands.add_cron(host, OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0)
    swept = commands.add_cron(
        host, "operator", CallableSlot.from_callback(sweep), "sweep", expression=EVERY_TEN, now=T0
    )
    stale = commands.add_cron(dead, seat_crons.SAFETY_OWNER, InboxSlot(SEAT), "stale", expression="17 * * * *", now=T0)
    due = check["due"]

    seat_crons.serve(host, now=due)
    host.run_due(now=due)
    seat_crons.fire(store, SLUG, due)
    seat_crons.serve(host, now=due)
    host.run_due(now=due)

    swarm = seat_crons.document(store, SLUG)
    moved = swarm.get(check["id"]).record
    assert (moved["owner"], moved["payload"], moved["expression"]) == (OWNER, "doc check", EVERY_TEN)
    assert check["id"] not in host.document()["entries"]
    assert host.document()["seat_docs"] == {SLUG: True}
    assert [view["id"] for view in commands.entries(host, "cron")] == [swept["id"]]
    assert _texts(redis) == ["doc check"]
    assert len(CALLED) == 1

    seat_crons.fire(store, SLUG, due + 600)
    seat_crons.serve(host, now=due + 600)
    host.run_due(now=due + 600)
    seat_crons.fire(store, SLUG, due + 601)

    assert _texts(redis) == ["doc check", "doc check"]
    assert len(CALLED) == 2
    assert dead.get(stale["id"]).record["state"] == "active"
    assert dead.get(stale["id"]).record["due"] == stale["due"]


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_relayed_copy_of_a_cron_the_swarm_document_holds_is_folded_into_it() -> None:
    redis, store, host = _world()
    kept = commands.add_cron(
        seat_crons.document(store, SLUG), OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0
    )
    commands.add_cron(host, OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0)

    seat_crons.serve(host, now=kept["due"])

    assert [view["id"] for view in commands.entries(seat_crons.document(store, SLUG), "cron")] == [kept["id"]]
    assert commands.entries(host, "cron") == []
    assert _texts(redis) == ["doc check"]


@pytest.mark.feature("seat-crons-swarm-document")
def test_ensure_writes_the_swarm_document(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, store, host = _world()
    monkeypatch.setattr(commands, "connect", lambda: host)

    seat_crons.ensure(seat_crons.scheduler(SLUG), store.config(SLUG), tmp_path)

    found = sorted(view["expression"] for view in commands.entries(seat_crons.document(store, SLUG), "cron"))
    assert found == ["17 * * * *", "19,49 * * * *", "3,23,53 * * * *"]
    assert commands.entries(host, "cron") == []
    assert host.document()["seat_docs"] == {SLUG: True}
