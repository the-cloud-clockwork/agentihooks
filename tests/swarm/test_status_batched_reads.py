"""The status report reads what it shows of its agents together, and shows what the readers of one agent give."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.hive import auth, join_report
from scripts.inbox.store import InboxStore
from scripts.swarm import idle, status
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2.runtime.observe import Observer, Thresholds

pytestmark = pytest.mark.unit

HIVES = ("", *(f"m{number}" for number in range(1, 7)))
CHECKS = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
MOST_REQUESTS = 150


def opened() -> RedisStore:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("sw", "agentihooks", 40, 0))
    for hive in filter(None, HIVES):
        redis.hset(f"{auth.PREFIX}:member:{hive}", mapping={"name": hive, "ledger": "digest"})
        redis.sadd(auth.INDEX, hive)
    return store


def started(store: RedisStore, number: int) -> AgentRecord:
    """An agent on one of the seven hives, with a heartbeat and mail to its name and to its seat."""
    seat, hive = f"eng-{number + 1}@sw", HIVES[number % len(HIVES)]
    name = store.next_name("sw", "eng")
    store.start_execution("sw", AgentRecord(name, "eng", f"t{number}", seat=seat, hive=hive))
    store.seats.occupy(seat, name, 1)
    store.redis.hset(store.key("sw", "state-since"), name, 1_000 + number)
    idle.beat(store.redis, "sw", name, idle.WORKING, 2_000 + number)
    inbox = InboxStore(store.redis)
    inbox.send("sender", name, f"to {name}")
    inbox.send("sender", seat, f"to {seat}")
    [agent] = [agent for agent in store.agents("sw") if agent.name == name]
    if hive:
        join_report.start(store.redis, "sw", agent, "session", CHECKS, {}, 3_000 + number)
    return agent


def shown(store: RedisStore, agents: list[AgentRecord]) -> dict[str, dict[str, Any]]:
    live: Any = SimpleNamespace(live_names=lambda: {agent.name for agent in agents})
    report = status.status_report(store, "sw", {"tasks": []}, live, None, [])
    return {row["name"]: row for row in report["agents"]}


def requests(store: RedisStore, agents: list[AgentRecord]) -> int:
    """How often one report goes to the store: each command alone, each one on a watching pipeline, each execute."""
    server: Any = cast(Any, store.redis).server
    before = server.requests
    assert len(shown(store, agents)) == len(agents)
    return server.requests - before


@pytest.mark.feature("swarm-status-batched-agent-reads")
def test_the_agent_rows_hold_what_the_readers_of_one_agent_give() -> None:
    store = opened()
    redis: Any = store.redis
    inbox = InboxStore(redis)
    inbox.send("sender", "sw-eng-90", "to an old name")
    agents = [started(store, number) for number in range(9)]
    names = [agent.name for agent in agents]
    store.names.alias("sw-eng-90", names[1])
    store.seats.record_exit(names[2], agents[2].seat, "exited")
    observer = Observer(store, "local", Thresholds.from_environ({}))
    seen = observer.observe("sw", agents[3], [], 5_000.0)
    join_report.end(redis, "m4", agents[4].execution_id, "session", "gone", "ended", 6_000)
    earlier = replace(agents[5], generation=agents[5].generation - 1)
    redis.delete(join_report.key("m5"))
    join_report.start(redis, "sw", earlier, "session", CHECKS, {}, 6_000)
    redis.delete(idle.key("sw", "heartbeat", names[7]))
    redis.hdel(store.key("sw", "state-since"), names[8])
    lost = InboxStore(redis, world="m6").pending_items(names[6])[0]
    redis.delete(InboxStore(redis, world="m6").key("item", lost.id))

    rows = shown(store, agents)

    texts = {name: sorted(item["text"] for item in rows[name]["inbox"]) for name in names}
    assert texts == {
        **{agent.name: sorted([f"to {agent.name}", f"to {agent.seat}"]) for agent in agents},
        names[1]: sorted(["to an old name", f"to {names[1]}", "to eng-2@sw"]),
        names[2]: [f"to {names[2]}"],
        names[6]: ["to eng-7@sw"],
    }
    assert InboxStore(redis, world="m6").pending_items(names[6]) == []
    for number, agent in enumerate(agents):
        row = rows[agent.name]
        assert row["inbox"] == [
            {"text": item.text, "sender": "sender", "state": "pending"}
            for world in inbox.worlds()
            for item in world.pending_mail(agent.name)
        ]
        assert row["hive_join"] == join_report.read(redis, agent)
        assert row["state_since"] == (0 if number == 8 else 1_000 + number)
    assert [rows[name]["hive_join"].get("status") for name in names] == [
        None, "running", "running", "running", "ended", None, "running", None, "running",
    ]  # fmt: skip
    assert [rows[names[number]]["observation"]["observed_at"] for number in (0, 1, 3, 7)] == [
        2.0,
        2.001,
        seen.observed_at,
        None,
    ]
    assert rows[names[3]]["observation"]["state"] == seen.state.value
    assert rows[names[0]]["observation"]["sources"]["heartbeat"]["value"] == idle.WORKING


@pytest.mark.feature("hive-names-on-page")
def test_each_agent_row_carries_the_name_of_its_hive_beside_the_id() -> None:
    from scripts.hive import registry

    store = opened()
    registry.update(store.redis, "m1", ["name=hive-jr63"])
    registry.update(store.redis, "m2", ["max-agents=1"])
    agents = [started(store, number) for number in range(1, 4)]
    rows = shown(store, agents)
    assert [(rows[agent.name]["hive"], rows[agent.name]["hive_name"]) for agent in agents] == [
        ("m1", "hive-jr63"),
        ("m2", "unnamed hive"),
        ("m3", "unnamed hive"),
    ]


@pytest.mark.feature("swarm-status-batched-agent-reads")
def test_a_report_over_forty_agents_makes_no_more_requests_than_one_over_ten() -> None:
    made: dict[int, int] = {}
    for count in (10, 40):
        store = opened()
        agents = [started(store, number) for number in range(count)]
        shown(store, agents)
        made[count] = requests(store, agents)
    print("store requests of one report by agents", made)
    assert made[40] == made[10]
    assert made[40] < MOST_REQUESTS
