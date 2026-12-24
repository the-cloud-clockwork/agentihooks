"""The claim lease renewal for agents the hub owns, which the tick reap pass leaves out of its judging."""

import json
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from scripts.hub import owned_leases
from scripts.swarm.store import AgentRecord, RedisStore

pytestmark = pytest.mark.unit

LEASE_MS = 600_000
SHORT_MS = 1_000


def _agent(name: str, task: str) -> AgentRecord:
    return AgentRecord(name, "ci", task, execution_id=f"exe-{name}", generation=1, hive="hive-one")


def _store(*agents: AgentRecord) -> RedisStore:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    for agent in agents:
        store.redis.hset(store.key("sw", "executions"), agent.execution_id, json.dumps(asdict(agent)))
        store.redis.hset(store.key("sw", "agents"), agent.name, json.dumps(asdict(agent)))
        store.redis.set(store.key("sw", "claim", agent.task), agent.name, px=SHORT_MS)
    return store


def _backend(monkeypatch: pytest.MonkeyPatch, backend: str) -> None:
    monkeypatch.setattr(owned_leases.BusConfig, "from_environ", lambda: SimpleNamespace(backend=backend))


@pytest.mark.feature("hub-owned-claim-lease-renewal")
def test_the_agent_the_legacy_list_leaves_out_gets_a_full_claim_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    legacy, owned = _agent("ci@a-1", "t1"), _agent("ci@a-2", "t2")
    store = _store(legacy, owned)
    _backend(monkeypatch, "nats")
    owned_leases.renew(store, "sw", [legacy], LEASE_MS)
    assert LEASE_MS - SHORT_MS < store.redis.pttl(store.key("sw", "claim", "t2")) <= LEASE_MS
    assert store.redis.pttl(store.key("sw", "claim", "t1")) <= SHORT_MS


@pytest.mark.feature("hub-owned-claim-lease-renewal")
@pytest.mark.parametrize(("left_ms", "renewed"), [(LEASE_MS // 2 - 1_000, True), (LEASE_MS - 1_000, False)])
def test_a_claim_with_over_half_its_lease_left_is_not_written(
    monkeypatch: pytest.MonkeyPatch, left_ms: int, renewed: bool
) -> None:
    store = _store(_agent("ci@a-2", "t2"))
    store.redis.pexpire(store.key("sw", "claim", "t2"), left_ms)
    _backend(monkeypatch, "nats")
    refresh = Mock()
    monkeypatch.setattr(store, "refresh", refresh)
    owned_leases.renew(store, "sw", [], LEASE_MS)
    assert refresh.call_args_list == ([call("sw", "t2", "ci@a-2", LEASE_MS)] if renewed else [])


@pytest.mark.feature("hub-owned-claim-lease-renewal")
def test_a_claim_another_agent_holds_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    owned = _agent("ci@a-2", "t2")
    store = _store(owned)
    store.redis.set(store.key("sw", "claim", "t2"), "ci@a-3", px=SHORT_MS)
    _backend(monkeypatch, "nats")
    owned_leases.renew(store, "sw", [], LEASE_MS)
    assert store.redis.get(store.key("sw", "claim", "t2")) == "ci@a-3"
    assert store.redis.pttl(store.key("sw", "claim", "t2")) <= SHORT_MS


@pytest.mark.feature("hub-owned-claim-lease-renewal")
def test_a_lapsed_claim_is_never_taken_back(monkeypatch: pytest.MonkeyPatch) -> None:
    owned = _agent("ci@a-2", "t2")
    store = _store(owned)
    store.redis.delete(store.key("sw", "claim", "t2"))
    _backend(monkeypatch, "nats")
    owned_leases.renew(store, "sw", [], LEASE_MS)
    assert store.redis.exists(store.key("sw", "claim", "t2")) == 0


@pytest.mark.feature("hub-renewal-skips-finished-agents")
def test_a_finished_agent_claim_is_left_to_lapse(monkeypatch: pytest.MonkeyPatch) -> None:
    finished = replace(_agent("ci@a-2", "t2"), state="finished")
    working = _agent("ci@a-3", "t3")
    store = _store(finished, working)
    _backend(monkeypatch, "nats")
    owned_leases.renew(store, "sw", [], LEASE_MS)
    assert 0 < store.redis.pttl(store.key("sw", "claim", "t2")) <= SHORT_MS
    assert LEASE_MS - SHORT_MS < store.redis.pttl(store.key("sw", "claim", "t3")) <= LEASE_MS


@pytest.mark.feature("hub-owned-claim-lease-renewal")
def test_the_memory_backend_owns_no_agent_and_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Mock()
    _backend(monkeypatch, "memory")
    owned_leases.renew(store, "sw", [], LEASE_MS)
    assert store.mock_calls == []


@pytest.mark.feature("hub-claim-lease-pass-timer")
def test_a_renewal_call_renews_a_live_claim_and_leaves_a_finished_one(monkeypatch: pytest.MonkeyPatch) -> None:
    live, finished = _agent("ci@a-2", "t2"), replace(_agent("ci@a-3", "t3"), state="finished")
    store = _store(live, finished)
    _backend(monkeypatch, "nats")
    owned_leases.Renewal(store, "sw", LEASE_MS)()
    assert LEASE_MS - SHORT_MS < store.redis.pttl(store.key("sw", "claim", "t2")) <= LEASE_MS
    assert 0 < store.redis.pttl(store.key("sw", "claim", "t3")) <= SHORT_MS


@pytest.mark.feature("hub-claim-lease-pass-timer")
def test_no_renewal_runs_once_revoked(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(_agent("ci@a-2", "t2"))
    _backend(monkeypatch, "nats")
    renewal = owned_leases.Renewal(store, "sw", LEASE_MS)
    renewal.revoke()
    renewal()
    assert store.redis.pttl(store.key("sw", "claim", "t2")) <= SHORT_MS


@pytest.mark.feature("hub-claim-lease-pass-timer")
def test_a_sweep_stops_before_its_next_agent_once_revoked(monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = _agent("ci@a-2", "t2"), _agent("ci@a-3", "t3")
    store = _store(first, second)
    _backend(monkeypatch, "nats")
    renewal = owned_leases.Renewal(store, "sw", LEASE_MS)
    real_refresh = store.refresh
    seen: list[str] = []

    def refresh(slug: str, task: str, agent: str, lease_ms: int) -> bool:
        seen.append(agent)
        renewal.revoke()
        return real_refresh(slug, task, agent, lease_ms)

    monkeypatch.setattr(store, "refresh", refresh)
    renewal()
    assert seen == ["ci@a-2"]
    assert LEASE_MS - SHORT_MS < store.redis.pttl(store.key("sw", "claim", "t2")) <= LEASE_MS
    assert 0 < store.redis.pttl(store.key("sw", "claim", "t3")) <= SHORT_MS


@pytest.mark.feature("hub-claim-lease-pass-timer")
@pytest.mark.wall_clock
def test_starting_the_renewal_does_not_wait_on_a_slow_first_call(monkeypatch: pytest.MonkeyPatch) -> None:
    import time
    from threading import Event

    store = _store(_agent("ci@a-2", "t2"))
    _backend(monkeypatch, "nats")
    gate = Event()
    real_agents = store.agents

    def slow_agents(slug: str) -> list[AgentRecord]:
        gate.wait(10)
        return real_agents(slug)

    monkeypatch.setattr(store, "agents", slow_agents)
    began = time.monotonic()
    running = owned_leases.start(store, "sw", LEASE_MS)
    try:
        assert time.monotonic() - began < 1.0
        gate.set()
        deadline = time.monotonic() + 10.0
        while store.redis.pttl(store.key("sw", "claim", "t2")) <= SHORT_MS and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        running.stop()
    assert LEASE_MS - SHORT_MS < store.redis.pttl(store.key("sw", "claim", "t2")) <= LEASE_MS
