"""Automated cleanup reads what it decides on for all its agents together, and asks, records and ends as before."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import auth
from scripts.inbox.store import CLOSED, InboxStore
from scripts.swarm import automated_gc, idle, outage
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
HIVES = ("", *(f"m{number}" for number in range(1, 7)))
START = 1_000
LIMIT = automated_gc.LIMIT_MS
ASKED_AT = START + LIMIT
MOST_REQUESTS = 100


def opened() -> RedisStore:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig(SLUG, "agentihooks", 40, 0))
    for hive in filter(None, HIVES):
        redis.hset(f"{auth.PREFIX}:member:{hive}", mapping={"name": hive, "ledger": "digest"})
        redis.sadd(auth.INDEX, hive)
    return store


def started(store: RedisStore, number: int, automated: bool = True) -> AgentRecord:
    seat, hive = f"eng-{number + 1}@{SLUG}", HIVES[number % len(HIVES)]
    name = store.next_name(SLUG, "eng")
    decision = {"automated": {"swarm": SLUG, "seat": seat}} if automated else {}
    record = AgentRecord(name, "eng", f"t{number}", seat=seat, hive=hive, started_at=START, profile_decision=decision)
    store.start_execution(SLUG, record)
    store.seats.occupy(seat, name, 1)
    [agent] = [agent for agent in store.agents(SLUG) if agent.name == name]
    return agent


def runtime_of(busy: set[str] | frozenset[str] = frozenset()) -> Mock:
    runtime = Mock()
    runtime.observe.side_effect = lambda agent: SimpleNamespace(
        state="working" if agent.name in busy else "idle", typed="", prompt_title="", provider_error=""
    )
    runtime.retire.return_value = True
    runtime.nudge.return_value = None
    return runtime


def question(store: RedisStore, agent: AgentRecord) -> Any:
    for world in InboxStore(store.redis).worlds():
        for item in world.inbox(agent.name):
            if item.state not in CLOSED and item.text == automated_gc.TEXT:
                return world, item
    return None, None


def reply(store: RedisStore, agent: AgentRecord, text: str) -> None:
    world, item = question(store, agent)
    world.reply(item.id, agent.name, text)


def idle_answers(store: RedisStore, agent: AgentRecord, count: int) -> None:
    record = automated_gc.state(store, SLUG, agent)
    record["idle_answers"] = count
    automated_gc._save(store, SLUG, agent, record)


@pytest.mark.feature("automated-cleanup-batched-reads")
def test_a_mixed_swarm_is_asked_recorded_and_ended_in_the_order_it_was() -> None:
    store = opened()
    roles = [
        "untagged", "busy", "provider error", "working", "waiting", "due", "unanswered", "idle reply", "third idle",
        "work reply", "gone question", "collected", "due", "idle reply",
    ]  # fmt: skip
    agents = [started(store, number, role != "untagged") for number, role in enumerate(roles)]
    role = {agent.name: roles[number] for number, agent in enumerate(agents)}
    busy = {name for name, kind in role.items() if kind == "busy"}
    runtime, ledger = runtime_of(busy), Mock()
    for agent in agents:
        if role[agent.name] == "third idle":
            idle_answers(store, agent, 2)
    first = automated_gc.run(SLUG, store, ledger, runtime, ASKED_AT)
    order = [agent.name for agent in store.agents(SLUG)]
    askable = {"provider error", "working", "waiting", "due", "unanswered", "idle reply", "third idle"}
    askable |= {"work reply", "gone question", "collected"}
    assert first == [f"asked automated agent {name} what it is doing" for name in order if role[name] in askable]

    later = ASKED_AT + LIMIT
    for agent in agents:
        kind = role[agent.name]
        if kind == "provider error":
            store.redis.set(store.key(SLUG, outage.PANE, agent.name), "provider down")
        if kind == "working":
            idle.beat(store.redis, SLUG, agent.name, idle.WORKING, later)
        if kind == "waiting":
            idle.declare_wait(store.redis, SLUG, agent.name, later + 60_000, "a check run", later - 1)
        if kind in {"idle reply", "third idle"}:
            reply(store, agent, automated_gc.IDLE_ANSWER)
        if kind == "work reply":
            reply(store, agent, "reviewing a pull request")
        if kind == "gone question":
            world, item = question(store, agent)
            world.redis.delete(world.key("item", item.id))
        if kind == "collected":
            idle_answers(store, agent, 3)
    second = automated_gc.run(SLUG, store, ledger, runtime, later)

    expected = {
        "due": [],
        "unanswered": [],
        "idle reply": ["recorded activity answer from {}", "asked automated agent {} what it is doing"],
        "third idle": ["recorded activity answer from {}", "collected automated agent {} after three idle answers"],
        "work reply": ["recorded activity answer from {}", "asked automated agent {} what it is doing"],
        "gone question": ["asked automated agent {} what it is doing"],
        "collected": ["collected automated agent {} after three idle answers"],
    }
    assert second == [line.format(name) for name in order for line in expected.get(role[name], [])]
    retired = [name for name in order if role[name] in {"third idle", "collected"}]
    assert [call.args[0].name for call in runtime.retire.call_args_list] == retired
    assert {agent.name for agent in store.agents(SLUG)} == set(order) - set(retired)
    for agent in (agent for agent in agents if agent.name not in retired):
        record = automated_gc.state(store, SLUG, agent)
        kind = role[agent.name]
        assert record["idle_answers"] == (1 if kind == "idle reply" else 0), kind
        assert [answer["text"] for answer in record["answers"]] == {
            "idle reply": [automated_gc.IDLE_ANSWER],
            "work reply": ["reviewing a pull request"],
        }.get(kind, []), kind
        assert bool(record["request"]) == (kind in askable), kind
    assert [call.args[0].name for call in runtime.observe.call_args_list].count(agents[2].name) == 1


@pytest.mark.feature("automated-cleanup-batched-reads")
def test_an_agent_that_begins_work_after_the_reads_is_not_ended() -> None:
    store = opened()
    agent = started(store, 3)
    idle_answers(store, agent, 3)
    runtime = runtime_of()

    def observe(observed: AgentRecord) -> SimpleNamespace:
        idle.beat(store.redis, SLUG, observed.name, idle.WORKING, ASKED_AT)
        return SimpleNamespace(state="idle", typed="", prompt_title="", provider_error="")

    runtime.observe.side_effect = observe
    assert automated_gc.run(SLUG, store, Mock(), runtime, ASKED_AT) == []
    runtime.retire.assert_not_called()
    assert [a.name for a in store.agents(SLUG)] == [agent.name]


@pytest.mark.feature("automated-cleanup-batched-reads")
@pytest.mark.parametrize("change", ["work", "outage"])
def test_an_agent_that_changes_after_the_reads_is_not_asked(change: str) -> None:
    store = opened()
    for number in (3, 4):
        started(store, number)
    first, later = store.agents(SLUG)
    runtime = runtime_of()

    def observe(observed: AgentRecord) -> SimpleNamespace:
        if observed.name == first.name and change == "work":
            idle.beat(store.redis, SLUG, later.name, idle.WORKING, ASKED_AT)
        if observed.name == first.name and change == "outage":
            store.redis.set(store.key(SLUG, outage.PANE, later.name), "provider down")
        return SimpleNamespace(state="idle", typed="", prompt_title="", provider_error="")

    runtime.observe.side_effect = observe
    asked = automated_gc.run(SLUG, store, Mock(), runtime, ASKED_AT)
    assert asked == [f"asked automated agent {first.name} what it is doing"]
    assert question(store, later) == (None, None)
    assert automated_gc.state(store, SLUG, later)["request"] == ""


def requests(store: RedisStore, monkeypatch: pytest.MonkeyPatch, at: int) -> int:
    """How often one sweep goes to the store: each command alone, each one on a watching pipeline, each execute."""
    made: list[Any] = []
    batches: list[Any] = []
    redis: Any = store.redis
    pipe_type = type(redis.pipeline())
    execute = pipe_type.execute

    def alone(*command: Any) -> None:
        if not batches:
            made.append(command)

    def batched(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        made.append(pipe)
        batches.append(pipe)
        try:
            return execute(pipe, *args, **kwargs)
        finally:
            batches.pop()

    with monkeypatch.context() as patch:
        patch.setattr(redis.server, "on_command", alone)
        patch.setattr(pipe_type, "execute", batched)
        assert automated_gc.run(SLUG, store, Mock(), runtime_of(), at) == []
    return len(made)


@pytest.mark.feature("automated-cleanup-batched-reads")
def test_a_sweep_over_forty_agents_makes_no_more_requests_than_one_over_ten(monkeypatch: pytest.MonkeyPatch) -> None:
    made: dict[int, int] = {}
    for count in (10, 40):
        store = opened()
        agents = [started(store, number) for number in range(count)]
        for agent in agents:
            idle.beat(store.redis, SLUG, agent.name, idle.IDLE, START)
        assert len(automated_gc.run(SLUG, store, Mock(), runtime_of(), ASKED_AT)) == count
        made[count] = requests(store, monkeypatch, ASKED_AT + 1)
    print("store requests of one automated cleanup sweep by agents", made)
    assert made[40] == made[10]
    assert made[40] < MOST_REQUESTS
