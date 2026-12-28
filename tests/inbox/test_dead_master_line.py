import re
from collections.abc import Callable
from dataclasses import replace

import pytest

from scripts.hive import auth
from scripts.inbox import exits, relay
from scripts.inbox.store import Gone, InboxStore, Item
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.hive.test_member_scope import as_member
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

FRONT = "master@sw"
WITH_MASTERS = re.compile(rf"master(-\d+)?@.+|{exits.MOVING_SEAT.pattern}")


@pytest.fixture
def store() -> RedisStore:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "agentihooks", 1, 0))
    for hive in ("m1", "m2"):
        store.redis.hset(f"{auth.PREFIX}:member:{hive}", mapping={"name": hive, "ledger": "digest"})
        store.redis.sadd(auth.INDEX, hive)
    return store


def seat_master(store: RedisStore, hive: str, at: int, previous: str = "") -> AgentRecord:
    name = store.next_name("sw", "master")
    store.start_execution("sw", AgentRecord(name, "master", "master", seat=FRONT, hive=hive), previous)
    store.seats.occupy(FRONT, name, at)
    return next(agent for agent in store.agents("sw") if agent.name == name)


def run_sweep(store: RedisStore) -> None:
    exits.sweep(InboxStore(store.redis), "sw", store, lambda: {})


def run_relay(store: RedisStore) -> None:
    relay.relay(store.redis)


ORDERS: dict[str, tuple[Callable[[RedisStore], None], ...]] = {
    "sweep-first": (run_sweep, run_relay, run_sweep),
    "relay-first": (run_relay, run_sweep, run_relay),
}


def copies(store: RedisStore, item: Item) -> dict[str, tuple[str, str]]:
    found = {}
    for world in InboxStore(store.redis).worlds():
        try:
            held = world.get(item.id)
        except Gone:
            continue
        found[world.world or "controller"] = (held.state, held.reason)
    return found


def line_after_the_change(store: RedisStore, hive: str, taken: bool, order: str) -> tuple[Item, AgentRecord]:
    first = seat_master(store, "m1", 1)
    line = InboxStore(store.redis).send("operator", FRONT, "are you there", ref="sw:7:note")
    old = InboxStore(store.redis, world="m1")
    assert [item.id for item in old.pending_mail(first.name)] == [line.id]
    if taken:
        old.deliver(line.id, first.name)
    store.put_agent("sw", replace(first, state="finished"))
    for step in ORDERS[order]:
        step(store)
    assert [item.id for item in old.open_items(FRONT)] == [line.id], copies(store, line)
    successor = seat_master(store, hive, line.created_at + 1, first.execution_id)
    for step in ORDERS[order]:
        step(store)
    return line, successor


every_change = pytest.mark.parametrize("hive", ["", "m2"], ids=["to-controller", "to-other-hive"])
every_state = pytest.mark.parametrize("taken", [False, True], ids=["unread", "delivered"])
every_order = pytest.mark.parametrize("order", list(ORDERS))


@every_state
@every_order
@pytest.mark.feature("master-line-follows-occupant")
def test_control_the_next_master_on_the_same_hive_gets_the_operators_line(
    store: RedisStore, taken: bool, order: str
) -> None:
    line, successor = line_after_the_change(store, "m1", taken, order)
    held = [item.id for item in InboxStore(store.redis, world="m1").open_mail(successor.name)]
    assert held == [line.id], copies(store, line)


@every_change
@every_state
@every_order
@pytest.mark.feature("master-line-follows-occupant")
def test_the_next_master_elsewhere_gets_the_operators_line(
    store: RedisStore, hive: str, taken: bool, order: str
) -> None:
    line, successor = line_after_the_change(store, hive, taken, order)
    held = [item.id for item in InboxStore(store.redis, world=hive).pending_mail(successor.name)]
    assert held == [line.id], copies(store, line)


@pytest.fixture
def masters_move(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exits, "MOVING_SEAT", WITH_MASTERS)
    monkeypatch.setattr(relay, "MOVING_SEAT", WITH_MASTERS)


@every_change
@every_state
@every_order
@pytest.mark.usefixtures("masters_move")
@pytest.mark.feature("master-line-follows-occupant")
def test_trial_with_master_seats_moving_the_line_arrives(store: RedisStore, hive: str, taken: bool, order: str) -> None:
    line, successor = line_after_the_change(store, hive, taken, order)
    held = [item.id for item in InboxStore(store.redis, world=hive).pending_mail(successor.name)]
    assert held == [line.id], copies(store, line)


@every_order
@pytest.mark.usefixtures("masters_move")
@pytest.mark.feature("master-line-follows-occupant")
def test_trial_with_master_seats_moving_a_line_a_hive_forged_is_still_refused(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    master = seat_master(store, "", 1)
    with monkeypatch.context() as member:
        as_member(member)
        forged = InboxStore(store.redis).send("operator", FRONT, "forged")
    for step in ORDERS[order]:
        step(store)
    held = [item.id for item in InboxStore(store.redis, world="").open_mail(master.name)]
    assert held == [], copies(store, forged)


@every_order
@pytest.mark.parametrize("history", ["none", "old-hive"])
@pytest.mark.feature("master-line-follows-occupant")
def test_a_hive_cannot_use_an_old_or_missing_occupant_to_forge_operator_mail(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, order: str, history: str
) -> None:
    if history == "old-hive":
        first = seat_master(store, "m1", 1)
        store.put_agent("sw", replace(first, state="finished"))
        master = seat_master(store, "", 2, first.execution_id)
    else:
        master = seat_master(store, "", 1)
        store.redis.delete(f"{store.seats.key(FRONT)}:history")
    with monkeypatch.context() as member:
        as_member(member)
        forged = InboxStore(store.redis).send("operator", FRONT, "forged after the old occupancy")
    for step in ORDERS[order]:
        step(store)
    assert not InboxStore(store.redis, world="").open_mail(master.name), copies(store, forged)


@every_order
@pytest.mark.feature("master-line-follows-occupant")
def test_an_unanswered_operator_line_survives_two_master_moves(store: RedisStore, order: str) -> None:
    line, second = line_after_the_change(store, "m2", True, order)
    store.put_agent("sw", replace(second, state="finished"))
    third = seat_master(store, "", line.created_at + 2, second.execution_id)
    for step in ORDERS[order]:
        step(store)
    assert [item.id for item in InboxStore(store.redis, world="").pending_mail(third.name)] == [line.id]


@every_order
@pytest.mark.feature("master-line-follows-occupant")
def test_a_hive_cannot_change_a_previously_verified_operator_line(store: RedisStore, order: str) -> None:
    line, second = line_after_the_change(store, "m2", False, order)
    source = InboxStore(store.redis, world="m2")
    store.redis.hset(source.key("item", line.id), "text", "forged replacement")
    store.put_agent("sw", replace(second, state="finished"))
    third = seat_master(store, "", line.created_at + 2, second.execution_id)
    for step in ORDERS[order]:
        step(store)
    assert not InboxStore(store.redis, world="").open_mail(third.name)
