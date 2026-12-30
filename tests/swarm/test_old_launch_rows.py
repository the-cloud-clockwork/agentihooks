"""The engine migration drops the launch rows nothing has written since events became the only engine."""

import json
from dataclasses import replace

import pytest

from scripts.swarm import engine_migration
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.helpers import store_seed

pytestmark = pytest.mark.unit

ORIGIN = "github.com/the-cloud-clockwork/agentihooks"
NOW = 1_800_000_000_000
DAY = 24 * 3600 * 1000


def opened(slug: str = "busy", live: bool = True) -> RedisStore:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(replace(SwarmConfig(slug, "/missing", 1, 1), repo_origin=ORIGIN))
    if live:
        store.put_agent(slug, AgentRecord("engineer@live", "eng", "t-live", seat=f"eng-1@{slug}"))
    return store


def launched(store: RedisStore, slug: str, name: str, state: str, at: int) -> None:
    store_seed.record_launch(store, slug, AgentRecord(name, "eng", f"t-{name}", started_at=at), state)


def kept(store: RedisStore, slug: str) -> list[str]:
    return sorted(store.redis.hgetall(store.key(slug, "launches")))


@pytest.mark.feature("old-launch-rows-dropped")
def test_rows_older_than_thirty_days_leave_a_swarm_with_live_agents_whatever_their_state() -> None:
    store = opened()
    for number, state in enumerate(("started", "failed", "waiting", "pending")):
        launched(store, "busy", f"old@{number}", state, NOW - 31 * DAY - number)
    launched(store, "busy", "young@1", "started", NOW - 29 * DAY)
    launched(store, "busy", "young@2", "failed", NOW - 1)

    assert engine_migration.migrate(store, NOW) == {"busy": "unchanged: dropped 4 old launch rows"}
    assert kept(store, "busy") == ["young@1", "young@2"]
    assert engine_migration.migrate(store, NOW) == {"busy": "unchanged"}


@pytest.mark.feature("old-launch-rows-dropped")
def test_a_row_that_names_no_time_stays() -> None:
    store = opened()
    launched(store, "busy", "timeless@1", "started", 0)
    row = json.loads(store.redis.hget(store.key("busy", "launches"), "timeless@1"))
    store.redis.hset(store.key("busy", "launches"), "bare@1", json.dumps({key: row[key] for key in row if key != "at"}))

    assert engine_migration.migrate(store, NOW) == {"busy": "unchanged"}
    assert kept(store, "busy") == ["bare@1", "timeless@1"]


@pytest.mark.feature("old-launch-rows-dropped")
def test_more_old_rows_than_one_delete_takes_all_leave() -> None:
    store = opened()
    count = engine_migration.DROP_PAGE * 2 + 3
    for number in range(count):
        launched(store, "busy", f"old@{number}", "started", NOW - 40 * DAY)

    assert engine_migration.migrate(store, NOW) == {"busy": f"unchanged: dropped {count} old launch rows"}
    assert kept(store, "busy") == []


@pytest.mark.feature("old-launch-rows-dropped")
def test_the_stuck_and_the_old_rows_of_an_idle_swarm_are_both_named() -> None:
    store = opened("idle", live=False)
    launched(store, "idle", "stuck@1", "launching", NOW - 1)
    launched(store, "idle", "old@1", "started", NOW - 31 * DAY)

    outcome = engine_migration.migrate(store, NOW)["idle"]
    assert outcome == "unchanged: dropped 1 stuck launches: dropped 1 old launch rows"
    assert kept(store, "idle") == []
