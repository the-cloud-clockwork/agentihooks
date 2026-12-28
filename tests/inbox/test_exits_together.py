"""The exits sweep reads the open mail of the agents that left, and of their seats, together in each inbox world."""

from collections.abc import Iterable
from typing import Any

import pytest

from scripts.hive import auth, scope
from scripts.inbox import exits
from scripts.inbox.store import InboxStore, Item
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
Fleet = tuple[Any, RedisStore, InboxStore]


def fleet_of(*members: str) -> Fleet:
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 50, 0))
    for member in members:
        redis.hset(f"{auth.PREFIX}:member:{member}", mapping={"name": member, "ledger": "digest"})
        redis.sadd(auth.INDEX, member)
    return redis, store, InboxStore(redis)


@pytest.fixture
def fleet(monkeypatch: pytest.MonkeyPatch) -> Fleet:
    monkeypatch.setattr(scope, "member", lambda: "")
    return fleet_of("m1", "m2")


def seated(store: RedisStore, seat: str, hive: str = "", previous: str = "") -> str:
    name: str = store.next_name("sw", "eng")
    store.start_execution("sw", AgentRecord(name, "eng", "", seat=seat, hive=hive), previous)
    store.seats.occupy(seat, name, 1)
    return name


def leave(store: RedisStore, name: str) -> str:
    """Drop the agent and return the execution the next one on its seat follows."""
    [execution] = [agent.execution_id for agent in store.agents("sw") if agent.name == name]
    store.drop_agent("sw", name)
    return execution


def sweep_after_exits(exited: int, mail: bool) -> int:
    """The store requests of a sweep in three inbox worlds that finds that many agents just left."""
    redis, store, inbox = fleet_of("m1", "m2")
    exits.sweep(inbox, "sw", store, dict)
    names = [seated(store, f"eng-{n + 1}@sw") for n in range(exited)]
    items = [inbox.send("sender", name, "contract").id for name in names if mail]
    for name in names:
        store.drop_agent("sw", name)
    before = redis.server.requests
    assert exits.sweep(inbox, "sw", store, dict) == []
    asked: int = redis.server.requests - before
    assert [inbox.get(item).address for item in items] == [f"eng-{n + 1}@sw" for n in range(len(items))]
    assert all(store.seats.exits(names).values())
    return asked


@pytest.mark.feature("exits-sweep-reads-together")
@pytest.mark.parametrize(("mail", "each"), [(False, 5), (True, 55)])
def test_replay_of_the_store_requests_each_further_exit_adds_to_a_sweep(
    monkeypatch: pytest.MonkeyPatch, mail: bool, each: int
) -> None:
    monkeypatch.setattr(scope, "member", lambda: "")
    asked = {exited: sweep_after_exits(exited, mail) for exited in (1, 2, 6)}
    assert {"requests": asked, "each": (asked[6] - asked[2]) / 4} == {"requests": asked, "each": each}


@pytest.mark.feature("exits-sweep-reads-together")
def test_the_open_items_of_many_addresses_are_those_of_each(fleet: Fleet) -> None:
    redis, _, inbox = fleet
    held = {address: [inbox.send("sender", address, f"{n}").id for n in range(3)] for address in ("bob", "ann", "eve")}
    inbox.withdraw(held["bob"][1], "swarm", "over")
    redis.delete(inbox.key("item", held["ann"][0]))
    redis.srem(inbox.key("open-indexed"), "eve")
    redis.zadd(inbox.key("open", "bob"), {held["bob"][1]: 1})
    found = inbox.open_items_of(["bob", "ann", "eve", "nobody", "bob"])
    assert {address: [item.id for item in items] for address, items in found.items()} == {
        "bob": [held["bob"][0], held["bob"][2]],
        "ann": held["ann"][1:],
        "eve": held["eve"],
        "nobody": [],
    }
    assert found == {address: inbox.open_items(address) for address in found}
    assert redis.zscore(inbox.key("open", "bob"), held["bob"][1]) is None
    assert inbox.open_items_of([]) == {}


@pytest.mark.feature("exits-sweep-reads-together")
@pytest.mark.parametrize("hives", [("m1", "", "m2"), ("m1", "m1", "m1")])
def test_one_sweep_moves_the_mail_of_every_gone_occupant_of_a_seat_in_every_world(
    fleet: Fleet, hives: tuple[str, ...]
) -> None:
    _, store, inbox = fleet
    items: list[str] = []
    worlds: list[str] = []
    previous = ""
    for hive in hives:
        name = seated(store, "eng-1@sw", hive, previous)
        home = inbox.home_store(name)
        worlds.append(home.world)
        own, taken = (home.send("sender", address, "contract").id for address in (name, "eng-1@sw"))
        home.deliver(taken, name)
        items += [own, taken]
        previous = leave(store, name)
    assert worlds == list(hives)
    assert exits.sweep(inbox, "sw", store, dict) == []
    left = {
        item.id: [entry["state"] for entry in world.history(item.id)]
        for world in inbox.worlds()
        for item in world.open_items("eng-1@sw")
    }
    moved, returned = ["pending", "pending"], ["pending", "delivered", "pending"]
    assert left == {item: returned if at % 2 else moved for at, item in enumerate(items)}


@pytest.mark.feature("exits-sweep-reads-together")
def test_mail_that_reaches_a_gone_agent_after_the_sweep_read_it_is_moved_by_the_next_one(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, store, inbox = fleet
    gone = seated(store, "eng-1@sw")
    first = inbox.send("sender", gone, "contract").id
    store.drop_agent("sw", gone)
    record, late = inbox.seats.record_exit, list[str]()

    def meanwhile(name: str, seat: str, reason: str) -> None:
        late.append(inbox.send("sender", name, "one more").id)
        record(name, seat, reason)

    with monkeypatch.context() as patched:
        patched.setattr(inbox.seats, "record_exit", meanwhile)
        exits.sweep(inbox, "sw", store, dict)
    exits.sweep(inbox, "sw", store, dict)
    assert [inbox.get(item).address for item in (first, *late)] == ["eng-1@sw", "eng-1@sw"]


@pytest.mark.feature("exits-sweep-reads-together")
def test_the_registered_check_fails_once_each_inbox_is_read_alone_or_a_message_is_missed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import exits_together
    from scripts.swarm import fresh_proof

    check = exits_together.read_together
    assert fresh_proof.CHECKS["exits-read-together"] is check
    assert check()

    def nothing(mail: object, inbox: InboxStore, addresses: Iterable[str], quiet: Iterable[str] = ()) -> None:
        return None

    def missed(mail: object, inbox: InboxStore, address: str) -> list[Item]:
        return []

    with monkeypatch.context() as patched:
        patched.setattr(exits.OpenMail, "read_ahead", nothing)
        assert not check()
    monkeypatch.setattr(exits.OpenMail, "at", missed)
    assert not check()
