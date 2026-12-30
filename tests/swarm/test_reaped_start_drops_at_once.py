"""A failed seat start whose hive answered that it ended the process frees its seat at once; any other answer keeps it."""

from dataclasses import replace
from typing import Any

import pytest

from scripts.hive.orders import Ack, Orders
from scripts.swarm import seat_spawn
from scripts.swarm.store import SLAVE, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_v2 import slave_seats
from tests.store_double import StoreDouble
from tests.swarm.test_tick import FakeRuntime

SLUG, HIVE = "sw", "m1"
MISMATCH = SwarmError("hive launch acknowledgement does not match the live execution")


@pytest.fixture
def store() -> RedisStore:
    result = RedisStore(StoreDouble())
    result.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    return result


@pytest.fixture
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []
    monkeypatch.setattr("time.sleep", waits.append)
    return waits


def admitted(store: RedisStore) -> AgentRecord:
    name = store.next_name(SLUG, SLAVE)
    record = AgentRecord(name, SLAVE, "slave", seat=f"slave@{SLUG}", state="starting", started_at=1)
    store.put_agent(SLUG, record)
    return store.start_execution(SLUG, replace(record, hive=HIVE, runtime_target={"host_id": HIVE}, state="working"))


def receipt(store: RedisStore, agent: AgentRecord, generation: int = 0) -> str:
    order = f"reap:{SLUG}:{agent.execution_id}:{generation or agent.generation}"
    return Orders(store.redis).command_receipt(HIVE, order)


def answer(store: RedisStore, key: str, status: str) -> None:
    ack = Ack(status, {"host_id": HIVE, "pid": 12})
    store.redis.hset(key, mapping={"sent": "1", "ack": ack.encode()})


def lives(store: RedisStore, agent: AgentRecord) -> bool:
    runtime = FakeRuntime()
    runtime.live = {agent.name}
    return seat_spawn.may_live(store, SLUG, runtime, agent, MISMATCH, False, 1)


@pytest.mark.feature("slave-start-ack-own-beat")
def test_a_start_its_hive_ended_is_dead_though_the_last_report_still_names_it(
    store: RedisStore, slept: list[float]
) -> None:
    agent = admitted(store)
    answer(store, receipt(store, agent), "done")
    assert not lives(store, agent)
    assert slept == []


@pytest.mark.feature("slave-start-ack-own-beat")
def test_a_reap_answered_a_little_later_is_waited_for(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    agent = admitted(store)
    key = receipt(store, agent)
    store.redis.hset(key, mapping={"sent": "1"})
    monkeypatch.setattr("time.sleep", lambda _: answer(store, key, "done"))
    assert not lives(store, agent)


@pytest.mark.feature("slave-start-ack-own-beat")
def test_a_reap_the_hive_could_not_do_keeps_the_start(store: RedisStore, slept: list[float]) -> None:
    agent = admitted(store)
    answer(store, receipt(store, agent), "failed")
    assert lives(store, agent)
    assert slept == []


@pytest.mark.feature("slave-start-ack-own-beat")
def test_a_reap_nobody_answers_keeps_the_start_after_three_beats(store: RedisStore, slept: list[float]) -> None:
    agent = admitted(store)
    store.redis.hset(receipt(store, agent), mapping={"sent": "1"})
    assert lives(store, agent)
    assert sum(slept) == 45


@pytest.mark.feature("slave-start-ack-own-beat")
def test_a_start_nobody_reaped_is_judged_without_a_wait(store: RedisStore, slept: list[float]) -> None:
    assert lives(store, admitted(store))
    assert slept == []


@pytest.mark.feature("slave-start-ack-own-beat")
def test_the_reap_of_another_generation_says_nothing(store: RedisStore, slept: list[float]) -> None:
    agent = admitted(store)
    answer(store, receipt(store, agent, agent.generation + 1), "done")
    assert lives(store, agent)
    assert slept == []


@pytest.mark.feature("slave-start-ack-own-beat")
def test_an_end_that_names_no_process_keeps_the_start(store: RedisStore, slept: list[float]) -> None:
    agent = admitted(store)
    ack = Ack("done", {"host_id": HIVE})
    store.redis.hset(receipt(store, agent), mapping={"sent": "1", "ack": ack.encode()})
    assert lives(store, agent)


@pytest.mark.feature("slave-start-ack-own-beat")
def test_a_reopened_session_is_not_judged_by_the_end_of_its_earlier_process(
    store: RedisStore, slept: list[float]
) -> None:
    agent = admitted(store)
    answer(store, receipt(store, agent), "done")
    assert lives(store, replace(agent, launched_at=5))


@pytest.mark.feature("slave-start-ack-own-beat")
def test_the_seat_of_a_reaped_slave_takes_the_next_start(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    seat = f"slave@{SLUG}"
    name = store.next_name(SLUG, "master")
    master = AgentRecord(name, "master", "master", seat=f"master@{SLUG}", harness="claude", model="opus", effort="high")
    store.put_agent(SLUG, master)
    runtime = FakeRuntime()
    started: list[AgentRecord] = []

    def spawn(config: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> None:
        current = next(agent for agent in store.agents(SLUG) if agent.name == name)
        head = store.execution_occupants(SLUG).get(seat)
        before = head.execution_id if head and head.state == "ended" else ""
        agent = replace(current, hive=HIVE, runtime_target={"host_id": HIVE}, state="working")
        started.append(store.start_execution(SLUG, agent, before))
        runtime.live = {name}
        answer(store, receipt(store, started[-1]), "done")
        raise MISMATCH

    monkeypatch.setattr(runtime, "spawn", spawn)
    for _ in range(2):
        slave_seats._place(SLUG, store.config(SLUG), store, runtime, "slave", master, 1)
        assert seat not in slave_seats.taken_slave_seats(store, SLUG, {started[-1].name})
    assert [agent.generation for agent in started] == [1, 2]
