from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import seat_priority
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import account_slots, registry
from scripts.hive.orders import DONE, Ack, CommandOrder, Orders
from scripts.hub import preemption, seat_handover
from scripts.inbox.store import InboxStore
from scripts.swarm import idle, preempt
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble

SLUG = "priority-recovery"


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=4, max_ci=1, engine="events"))
    now = SimpleNamespace(ms=1_000_000)
    monkeypatch.setattr(store.redis.server.records(), "now_ms", lambda: now.ms)
    ledger = SimpleNamespace(
        metadata=lambda slug: {"_meta": {"rev": 1}},
        state=lambda slug: {"tasks": [], "phases": [], "freezes": []},
    )
    bus = open_bus(BusConfig(backend="memory"))
    monkeypatch.setattr(preemption.factory, "open_bus", Mock(return_value=Mock(state=bus.state)))
    registry.register(store.redis, "one", "one", ["/repo"])
    registry.beat(store.redis, "one", {"heartbeat_at": now.ms, "max_agents": 1})
    unsafe: set[str] = set()

    def command(orders: Orders, hive: str, order: CommandOrder) -> Ack:
        return Ack(
            DONE,
            {},
            work_state={
                "execution_id": order.execution_id,
                "generation": order.generation,
                "observed_at": now.ms,
                "known": True,
                "dirty": False,
                "unpushed": order.name in unsafe,
            },
        )

    monkeypatch.setattr(Orders, "command", command)
    reactor = preemption.Preemption(store, cast(Any, ledger), clock=lambda: now.ms)
    yield SimpleNamespace(store=store, now=now, bus=bus, reactor=reactor, unsafe=unsafe)
    bus.close()
    store.redis.close()


def holder(
    rig: SimpleNamespace,
    task: str,
    *,
    lane: str = "eng",
    hive: str = "one",
    idle_ticks: int = 1,
    since: int = 0,
    account: str = "account",
) -> AgentRecord:
    store = rig.store
    name = store.next_name(SLUG, lane, rig.now.ms)
    number = len(store.agents(SLUG)) + 1
    seat = f"{lane}-{number}@{SLUG}"
    if lane == "slave":
        seat = f"slave@{SLUG}"
    agent = store.start_execution(
        SLUG,
        AgentRecord(
            name,
            lane,
            task,
            seat=seat,
            hive=hive,
            harness="codex",
            account=account,
            idle_ticks=idle_ticks,
            started_at=rig.now.ms - 60_000,
        ),
    )
    store.claim(SLUG, task, name, 600_000)
    if since:
        idle.declare_wait(store.redis, SLUG, name, rig.now.ms + 600_000, "checks", since)
    return agent


def waiting(rig: SimpleNamespace, resource: str, *, lane: str = "expert", hive: str = "") -> None:
    request = seat_priority.Request(f"{SLUG}/empty-seat", lane, hive=hive)
    if resource == "account":
        report = {
            "slots": [{"harness": "codex", "account": "account", "cap": 1}],
            "sessions": {"codex:account": 1},
        }
        slots = account_slots.Slots(rig.bus, "one", lambda: report, clock=lambda: rig.now.ms)
        slots.heartbeat(report, {})
        slots.wait("next", "codex", "account", request, "account has no room")
    else:
        if resource.startswith("swarm:"):
            rig.store.update(SLUG, max_agents=1)
        answer = seat_priority.check(rig.store.redis, request, seat_priority.Room(resource, 1, 1))
        assert not answer.allowed


def requests(rig: SimpleNamespace, agent: AgentRecord) -> list[Any]:
    return [
        item
        for item in InboxStore(rig.store.redis).open_items(agent.name)
        if item.ref.startswith(f"{seat_handover.REF}:")
    ]


@pytest.mark.feature("seat-priority-cooperative-recovery")
@pytest.mark.parametrize("resource", ["hive:one", "slots:one", f"swarm:{SLUG}", "account"])
def test_a_qualified_high_class_wait_asks_a_safe_idle_holder_on_its_resource(
    rig: SimpleNamespace, resource: str
) -> None:
    agent = holder(rig, "lower")
    waiting(rig, resource)
    before = rig.store.config(SLUG)
    rig.reactor.poll()
    sent = requests(rig, agent)
    assert len(sent) == 1
    assert "handoff" in sent[0].text.lower()
    assert "push" in sent[0].text.lower()
    assert next(row for row in rig.store.agents(SLUG) if row.name == agent.name) == agent
    assert rig.store.config(SLUG) == before
    assert rig.store.redis.hget(rig.store.key(SLUG, preempt.VICTIMS), agent.name)


@pytest.mark.feature("seat-priority-cooperative-recovery")
def test_the_lowest_class_gives_room_before_a_longer_waiting_higher_class(rig: SimpleNamespace) -> None:
    higher = holder(rig, "higher", lane="slave", idle_ticks=0, since=rig.now.ms - 90_000)
    lower = holder(rig, "lower", idle_ticks=0, since=rig.now.ms - 1_000)
    waiting(rig, "hive:one", lane="master")
    rig.reactor.poll()
    assert len(requests(rig, lower)) == 1
    assert requests(rig, higher) == []


@pytest.mark.feature("seat-priority-cooperative-recovery")
def test_the_longest_waiting_safe_worker_gives_room_first(rig: SimpleNamespace) -> None:
    newer = holder(rig, "newer", idle_ticks=0, since=rig.now.ms - 1_000)
    oldest = holder(rig, "oldest", idle_ticks=0, since=rig.now.ms - 90_000)
    waiting(rig, "hive:one")
    rig.reactor.poll()
    assert len(requests(rig, oldest)) == 1
    assert requests(rig, newer) == []


@pytest.mark.feature("seat-priority-cooperative-recovery")
def test_unpushed_work_and_a_working_holder_are_spared(rig: SimpleNamespace) -> None:
    unpushed = holder(rig, "unpushed", idle_ticks=0, since=rig.now.ms - 90_000)
    working = holder(rig, "working", idle_ticks=0)
    safe = holder(rig, "safe", idle_ticks=0, since=rig.now.ms - 1_000)
    rig.unsafe.add(unpushed.name)
    waiting(rig, "hive:one")
    rig.reactor.poll()
    assert requests(rig, unpushed) == []
    assert requests(rig, working) == []
    assert len(requests(rig, safe)) == 1


@pytest.mark.feature("seat-priority-cooperative-recovery")
def test_unknown_work_protects_the_holder_until_its_own_hive_replies(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = holder(rig, "unknown")
    waiting(rig, "hive:one")
    with monkeypatch.context() as missing:
        missing.setattr(Orders, "command", lambda *args: None)
        rig.reactor.poll()
        assert requests(rig, agent) == []
    rig.now.ms += 10_000
    rig.reactor.poll()
    assert len(requests(rig, agent)) == 1


@pytest.mark.feature("seat-priority-cooperative-recovery")
def test_one_wait_episode_asks_one_holder_once_across_refreshes_and_resources(rig: SimpleNamespace) -> None:
    first = holder(rig, "first")
    second = holder(rig, "second")
    waiting(rig, "hive:one")
    waiting(rig, "slots:one")
    rig.reactor.poll()
    rig.now.ms += 10_000
    waiting(rig, "hive:one")
    rig.reactor.poll()
    assert sum(len(requests(rig, agent)) for agent in (first, second)) == 1


@pytest.mark.feature("seat-priority-cooperative-recovery")
@pytest.mark.parametrize("resource", ["hive:other", "slots:other", "account"])
def test_hive_affinity_and_unrelated_accounts_never_take_a_holders_place(rig: SimpleNamespace, resource: str) -> None:
    agent = holder(rig, "other-place", account="different")
    waiting(rig, resource, hive="other")
    rig.reactor.poll()
    assert requests(rig, agent) == []


@pytest.mark.feature("seat-priority-cooperative-recovery")
def test_lower_class_and_finished_waiters_do_not_displace_a_worker(rig: SimpleNamespace) -> None:
    agent = holder(rig, "kept")
    waiting(rig, "hive:one", lane="eng")
    rig.reactor.poll()
    assert requests(rig, agent) == []
    rig.store.put_agent(SLUG, replace(agent, state="finished"))
    waiting(rig, "hive:one")
    rig.now.ms += 10_000
    rig.reactor.poll()
    assert requests(rig, agent) == []


@pytest.mark.feature("seat-priority-cooperative-recovery")
def test_a_capacity_wait_keeps_its_numeric_limit_for_recovery(rig: SimpleNamespace) -> None:
    waiting(rig, "slots:one")
    [wait] = seat_priority.waiting(rig.store.redis, "slots:one")
    assert wait.limit == 1


@pytest.mark.feature("seat-priority-cooperative-recovery")
def test_a_refreshed_hive_cap_with_free_room_never_requests_a_handover(rig: SimpleNamespace) -> None:
    agent = holder(rig, "kept")
    waiting(rig, "hive:one")
    registry.beat(rig.store.redis, "one", {"max_agents": 2})
    rig.reactor.poll()
    assert requests(rig, agent) == []
