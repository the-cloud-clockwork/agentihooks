"""The exits sweep reads the agents once and resolves the inbox homes of their seats in a batch."""

import json
from typing import Any

import pytest

from scripts.hive import auth, scope
from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
SEAT = "eng-1@sw"
Fleet = tuple[Any, RedisStore, InboxStore]


@pytest.fixture
def fleet(monkeypatch: pytest.MonkeyPatch) -> Fleet:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(scope, "member", lambda: "")
    redis: Any = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 50, 0))
    redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    redis.sadd(auth.INDEX, "m1")
    return redis, store, InboxStore(redis)


def occupy(store: RedisStore, number: int, previous: str = "", task: str = "") -> str:
    name: str = store.next_name("sw", "eng")
    seat = f"eng-{number}@sw"
    row = AgentRecord(name, "eng", task or f"t{number}", seat=seat, hive="m1")
    store.start_execution("sw", row, previous)
    store.seats.occupy(seat, name, number)
    return name


def leave(store: RedisStore, name: str) -> str:
    """Drop the agent and return the execution its successor on the seat follows."""
    [execution] = [agent.execution_id for agent in store.agents("sw") if agent.name == name]
    store.drop_agent("sw", name)
    return execution


def placed(redis: Any, store: RedisStore, patch: pytest.MonkeyPatch, name: str, projection: str) -> None:
    if projection == "missing":
        redis.hdel(store.key("sw", "hosts"), name)
    elif projection == "disabled":
        patch.setenv("SWARM_HOST_PROJECTION_ENABLED", "false")
    else:
        redis.hset(store.key("sw", "hosts"), name, projection)


@pytest.mark.feature("exits-sweep-batch-home")
@pytest.mark.parametrize("projection", ["m1", "missing", "outside", "disabled"])
def test_one_home_follows_the_alias_the_seat_and_the_host_fallbacks(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, projection: str
) -> None:
    redis, store, inbox = fleet
    name = occupy(store, 1)
    store.names.alias("old-worker", name)
    placed(redis, store, monkeypatch, name, projection)
    expected = "" if projection == "outside" else "m1"
    found = [inbox.home(address) for address in (name, "old-worker", SEAT, "eng-9@sw", "unknown")]
    assert found == [expected, expected, expected, "", ""]


@pytest.mark.feature("exits-sweep-batch-home")
@pytest.mark.parametrize("projection", ["m1", "missing", "outside", "disabled"])
def test_many_homes_equal_the_home_of_each(fleet: Fleet, monkeypatch: pytest.MonkeyPatch, projection: str) -> None:
    redis, store, inbox = fleet
    name = occupy(store, 1)
    store.names.alias("old-worker", name)
    placed(redis, store, monkeypatch, name, projection)
    addresses = [name, "old-worker", SEAT, "eng-9@sw", "unknown"]
    assert inbox.homes(addresses) == {address: inbox.home(address) for address in addresses}


@pytest.mark.feature("exits-sweep-batch-home")
def test_many_homes_stay_on_the_controller_with_no_joined_member(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    _, store, inbox = fleet
    name = occupy(store, 1)
    monkeypatch.setattr(scope, "joined", lambda client: [])
    assert inbox.homes([name, SEAT]) == {name: "", SEAT: ""}
    assert inbox.homes([]) == {}


@pytest.mark.feature("exits-sweep-batch-home")
@pytest.mark.parametrize("taken", [False, True])
def test_a_sweep_that_settles_mail_in_every_world_reads_the_agents_once(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, taken: bool
) -> None:
    _, store, inbox = fleet
    gone, sender = occupy(store, 1), occupy(store, 2)
    source = inbox.home_store(gone)
    item = source.send(sender, SEAT if taken else gone, "work", task="old")
    if taken:
        source.deliver(item.id, gone)
    occupy(store, 1, leave(store, gone))
    agents = RedisStore.agents
    reads: list[str] = []

    def counted(client: RedisStore, slug: str) -> list[AgentRecord]:
        reads.append(slug)
        return agents(client, slug)

    monkeypatch.setattr(RedisStore, "agents", counted)
    exits.sweep(inbox, "sw", store, dict)
    assert reads == ["sw"]
    assert source.get(item.id).state == "cancelled"


@pytest.mark.feature("exits-sweep-batch-home")
def test_mail_of_an_occupant_admitted_while_the_sweep_reads_the_ledger_stays_open(fleet: Fleet) -> None:
    _, store, inbox = fleet
    gone = occupy(store, 1)
    source = inbox.home_store(gone)
    old = source.send("sender", gone, "old task", task="t1")
    live = occupy(store, 1, leave(store, gone))
    admitted: list[str] = []

    def tasks() -> dict[str, dict[str, str]]:
        occupy(store, 1, leave(store, live), task="new")
        admitted.append(source.send("sender", SEAT, "new task", task="new").id)
        return {"t1": {"id": "t1", "claimed_by": gone, "state": "claimed"}}

    exits.sweep(inbox, "sw", store, tasks)
    assert source.get(old.id).state == "cancelled"
    assert source.get(admitted[0]).state == "pending"


@pytest.mark.feature("exits-sweep-batch-home")
def test_mail_for_a_task_an_agent_picked_up_while_the_sweep_ran_stays_open(fleet: Fleet) -> None:
    _, store, inbox = fleet
    store.put_agent("sw", AgentRecord("sw-eng-1", "eng", "t1", seat=SEAT))
    store.seats.occupy(SEAT, "sw-eng-1", 1)
    sent: list[str] = []

    def tasks() -> dict[str, dict[str, str]]:
        store.put_agent("sw", AgentRecord("sw-eng-1", "eng", "t2", seat=SEAT))
        sent.extend(inbox.send("sender", SEAT, f"about {task}", task=task).id for task in ("t1", "t2"))
        return {}

    exits.sweep(inbox, "sw", store, tasks)
    assert [inbox.get(item).state for item in sent] == ["cancelled", "pending"]


@pytest.mark.feature("exits-sweep-batch-home")
def test_a_sweep_goes_on_past_a_quiet_seat_a_seat_just_left_and_mail_its_occupant_took(fleet: Fleet) -> None:
    _, store, inbox = fleet
    for number, seat in enumerate(("eng-4@sw", SEAT, "eng-2@sw")):
        store.put_agent("sw", AgentRecord(f"sw-eng-{number}", "eng", f"t{number}", seat=seat))
        store.seats.occupy(seat, f"sw-eng-{number}", 1)
    sent: list[str] = []

    def tasks() -> dict[str, dict[str, str]]:
        store.put_agent("sw", AgentRecord("sw-eng-1", "eng", "t3", seat="eng-3@sw"))
        for seat in (SEAT, "eng-2@sw", "eng-2@sw"):
            sent.append(inbox.send("sender", seat, "about old work", task="old").id)
        inbox.deliver(sent[1], "sw-eng-2")
        return {}

    exits.sweep(inbox, "sw", store, tasks)
    assert [inbox.get(item).state for item in sent] == ["pending", "delivered", "cancelled"]


@pytest.mark.feature("exits-sweep-batch-home")
def test_a_sweep_takes_the_reopened_names_of_a_world_after_one_that_has_none(fleet: Fleet) -> None:
    _, store, inbox = fleet
    name = occupy(store, 1)
    member = inbox.home_store(name)
    member.send("sender", name, "work")
    assert (inbox.reopened_exits(), member.reopened_exits()) == (set(), {name})
    exits.sweep(inbox, "sw", store, dict)
    assert member.reopened_exits() == set()


@pytest.mark.feature("exits-sweep-batch-home")
@pytest.mark.parametrize(
    ("changes", "seat", "expected"),
    [
        ({}, "", "t1"),
        ({"task": ""}, "", ""),
        ({"state": "finished"}, "", None),
        ({"state": "ended"}, "", None),
        ({}, SEAT, "t1"),
        ({}, "eng-2@sw", None),
    ],
)
def test_the_current_task_is_that_of_an_agent_at_work_on_the_seat(
    fleet: Fleet, changes: dict[str, str], seat: str, expected: str | None
) -> None:
    redis, store, _ = fleet
    row = {"name": "current", "lane": "eng", "task": "t1", "seat": SEAT, **changes}
    redis.hset(store.key("sw", "agents"), "current", json.dumps(row))
    assert store.execution_registry.current_task("sw", "current", seat) == expected
    assert store.execution_registry.current_task("sw", "absent", seat) is None


@pytest.mark.feature("exits-sweep-batch-home")
def test_a_notice_to_an_agent_whose_execution_ended_goes_to_its_master(fleet: Fleet) -> None:
    from dataclasses import replace

    _, store, inbox = fleet
    sender = occupy(store, 1)
    item = inbox.send(sender, "eng-2@sw", "contract")
    assert exits.notice_address(inbox, item) == sender
    [agent] = store.agents("sw")
    store.execution_registry.update("sw", replace(agent, state="ended"))
    assert exits.notice_address(inbox, item) == "master@sw"
