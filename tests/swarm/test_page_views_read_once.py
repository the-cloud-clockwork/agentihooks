"""The views behind the swarm page read what all their rows need together, never once for each row."""

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any, cast

import pytest

from scripts.swarm import lease, lifecycle
from scripts.swarm import recovery_view as rv
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
NOW = 1_000_000


def opened() -> RedisStore:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 60, 0, state="running"))
    return store


def requests(store: RedisStore, read: Callable[[], object]) -> int:
    """How often one read goes to the store."""
    server: Any = cast(Any, store.redis).server
    before = server.requests
    read()
    return server.requests - before


def waiting(store: RedisStore, number: int) -> AgentRecord:
    """A pod agent on its own seat whose attempt waits on a recovery decision."""
    named = AgentRecord(store.next_name(SLUG, "eng"), "eng", f"t{number}", seat=f"eng-{number}@{SLUG}")
    target = {"pod_namespace": "w", "pod_name": f"p{number}", "pod_uid": f"u{number}"}
    agent = store.start_execution(SLUG, replace(named, runtime_backend="kubernetes", runtime_target=target))
    material = {
        "execution_id": agent.execution_id,
        "generation": 1,
        "agent": agent.name,
        "seat": agent.seat,
        "task": agent.task,
        "reason": "node_lost",
        "fenced_at_ms": NOW - 61_000,
        "archive_watermark": 4096,
        "tail": "tail text",
        "checkpoint": None,
        "refused": [],
        "choices": {"native": "", "context": "", "fresh": ""},
        "decision": {"mode": rv.PENDING, "replacement": ""},
        "decided_at_ms": 0,
        "requested": "",
        "refused_request": None,
    }
    store.redis.hset(store.key(SLUG, rv.MATERIAL), agent.execution_id, json.dumps(material))
    return agent


@pytest.mark.feature("swarm-page-views-read-once")
def test_the_recovery_cards_of_eight_seats_ask_the_store_as_often_as_those_of_two() -> None:
    made: dict[int, int] = {}
    for count in (2, 8):
        store = opened()
        agents = [waiting(store, number) for number in range(1, count + 1)]
        cards = rv.view(store, SLUG, NOW)["cards"]
        assert [card["seat"] for card in cards] == [agent.seat for agent in agents]
        made[count] = requests(store, lambda store=store: rv.view(store, SLUG, NOW))
    print("store requests of one recovery view by seats", made)
    assert made[8] == made[2]


@pytest.mark.feature("swarm-page-views-read-once")
def test_a_recovery_card_of_an_attempt_that_left_its_seat_is_not_shown() -> None:
    store = opened()
    kept, gone = waiting(store, 1), waiting(store, 2)
    stale = json.loads(store.redis.hget(store.key(SLUG, rv.MATERIAL), gone.execution_id))
    store.redis.hset(store.key(SLUG, rv.MATERIAL), "exe-gone", json.dumps({**stale, "execution_id": "exe-gone"}))
    store.redis.hdel(store.key(SLUG, rv.MATERIAL), gone.execution_id)
    assert [card["agent"] for card in rv.view(store, SLUG, NOW)["cards"]] == [kept.name]


def controlled(store: RedisStore, count: int) -> list[AgentRecord]:
    """Agents of one swarm, the first with a control queued just now."""
    agents = [
        store.start_execution(
            SLUG, AgentRecord(store.next_name(SLUG, "eng"), "eng", f"t{number}", seat=f"eng-{number + 1}@{SLUG}")
        )
        for number in range(count)
    ]
    queued = {"state": "queued", "at": lease.now_ms(store)}
    store.redis.hset(lifecycle._key(store, SLUG, "ops"), "op-1", json.dumps(queued))
    store.redis.hset(lifecycle._key(store, SLUG, "pending"), agents[0].name, "op-1")
    return agents


@pytest.mark.feature("swarm-page-views-read-once")
def test_the_controls_of_forty_agents_ask_the_store_as_often_as_those_of_ten() -> None:
    made: dict[int, int] = {}
    for count in (10, 40):
        store = opened()
        first, *others = controlled(store, count)
        offers = lifecycle.view(store, SLUG, {}, {})["agents"]
        assert offers[first.name]["pending"] == "op-1"
        assert {offers[agent.name]["pending"] for agent in others} == {""}
        made[count] = requests(store, lambda store=store: lifecycle.view(store, SLUG, {}, {}))
    print("store requests of one controls view by agents", made)
    assert made[40] == made[10]


@pytest.mark.feature("swarm-page-views-read-once")
def test_a_queued_control_older_than_its_hold_is_no_longer_pending() -> None:
    store = opened()
    [agent] = controlled(store, 1)
    old = {"state": "queued", "at": lease.now_ms(store) - lifecycle.PENDING_MS}
    store.redis.hset(lifecycle._key(store, SLUG, "ops"), "op-1", json.dumps(old))
    assert lifecycle.view(store, SLUG, {}, {})["agents"][agent.name]["pending"] == ""
