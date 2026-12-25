"""The reap step reads every listed agent's recovery, heartbeat and wait values in one batched snapshot per
pass, the single reads answer from that snapshot what they answer from Redis, and the step's round trips stay fixed
as the agent count grows."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest

from scripts.events import memory
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.hive import auth, execution_events, reports, scope
from scripts.hub import owned_leases, reconciler
from scripts.swarm import agent_reads, automated_gc, fencing, idle, naming, outage, resume, tick
from scripts.swarm.naming import NameRegistry
from scripts.swarm.pane import PaneObservation
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import agents

pytestmark = pytest.mark.unit

SLUG = "fixture"
NOW = 1_800_000_000_000


@pytest.fixture(params=[False, True], ids=["document", "records"])
def store(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> RedisStore:
    """Return a swarm store in either fencing layout, judged from no hive."""
    from tests.store_double import StoreDouble

    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_BUS", raising=False)
    monkeypatch.setenv("SWARM_HOST_PROJECTION_ENABLED", "true")
    result = RedisStore(StoreDouble())
    result.create(SwarmConfig(SLUG, ".", 2, 0, state="running"))
    if request.param:
        fencing.migrate_records(result, SLUG, writers_upgraded=True)
    return result


class _Ledger:
    """A ledger that records each task update and answers the task reopened."""

    def __init__(self) -> None:
        self.updates: list[tuple[str, dict[str, Any]]] = []

    def update_task(self, slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> dict[str, Any]:
        """Record the update and answer the task reopened."""
        self.updates.append((task_id, fields))
        return {"state": "open", "claimed_by": ""}

    def task(self, slug: str, task_id: str) -> dict[str, Any]:
        """Answer no live row."""
        return {}


class _Absent:
    """A runtime that sees no live process and retires each agent at once."""

    def live_names(self) -> set[str]:
        """Answer no live process."""
        return set()

    def observe(self, agent: AgentRecord) -> PaneObservation:
        """Answer that the runtime did not see the agent."""
        return PaneObservation("unknown")

    def retire(self, agent: AgentRecord, homes: Any = ()) -> bool:
        """Answer the agent retired."""
        return True

    def refusal(self, agent: AgentRecord) -> dict[str, Any]:
        """Answer no refusal."""
        return {}


def _join(redis: Any, member: str) -> None:
    redis.hset(f"{auth.PREFIX}:member:{member}", mapping={"name": member, "ledger": "digest"})
    redis.sadd(auth.INDEX, member)


def _agent(store: RedisStore, hive: str = "") -> AgentRecord:
    name = store.next_name(SLUG, "eng")
    record = AgentRecord(
        name, "eng", f"task-{name}", started_at=NOW, hive=hive, seat=f"eng-{name.rsplit('-', 1)[-1]}@{SLUG}"
    )
    return store.start_execution(SLUG, record)


def _population(store: RedisStore, monkeypatch: pytest.MonkeyPatch, placement: str) -> list[AgentRecord]:
    """Start agents whose launches, recovery records, heartbeats and waits differ, under one host placement."""
    if placement != "unjoined":
        _join(store.redis, "m1")
    remote, local, renamed, quiet = _agent(store, "m1"), _agent(store), _agent(store), _agent(store, "m1")
    store.redis.set(NameRegistry(store.redis).key("alias", renamed.name), remote.name)
    if placement == "missing":
        store.redis.hdel(store.key(SLUG, "hosts"), remote.name, local.name, renamed.name, quiet.name)
    if placement == "disabled":
        store.redis.hset(store.key(SLUG, "hosts"), remote.name, "unknown")
        monkeypatch.setenv("SWARM_HOST_PROJECTION_ENABLED", "false")
    if placement == "member":
        monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "m1")
        monkeypatch.setenv("AGENTIHOOKS_SWARM_REDIS_URL", "redis://member.invalid")
        monkeypatch.setenv("AGENTIHOOKS_HIVE_REDIS_URL", "redis://member.invalid")
    record = {"state": "pending", "attempts": 1, "identity": [remote.task, remote.seat, "", 0, 0]}
    store.redis.hset(store.key(SLUG, resume.RECOVERY), remote.name, json.dumps(record))
    with scope.one_pass():
        idle.beat(store.redis, SLUG, remote.name, idle.WORKING, NOW)
        idle.beat(store.redis, SLUG, local.name, idle.IDLE, NOW - 1)
        idle.declare_wait(store.redis, SLUG, local.name, NOW + 3_600_000, "checks", NOW)
        idle.declare_wait(store.redis, SLUG, remote.name, NOW + 60_000, "reply", NOW, on="reply:item")
    return [remote, local, renamed, quiet]


def _answers(store: RedisStore, listed: list[AgentRecord]) -> dict[str, tuple[Any, ...]]:
    return {
        agent.name: (
            resume._recovery_record(store, SLUG, agent),
            idle.heartbeat(store.redis, SLUG, agent.name),
            idle.wait(store.redis, SLUG, agent.name),
        )
        for agent in listed
    }


def _count(redis: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    issued: list[Any] = []
    opened = redis.pipeline

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = opened(*args, **kwargs)
        run = pipe.execute

        def execute(*inner: Any, **options: Any) -> Any:
            issued.append(tuple(entry[0][0] for entry in pipe.command_stack))
            return run(*inner, **options)

        monkeypatch.setattr(pipe, "execute", execute)
        return pipe

    redis.server.on_alone = lambda *command: issued.append(command[0])
    monkeypatch.setattr(redis, "pipeline", pipeline)
    return issued


class _Idle(_Absent):
    """A runtime that sees the named agents live at an idle prompt and retires none."""

    def __init__(self, names: list[str]) -> None:
        """Keep the names of the live agents."""
        self.names = set(names)

    def live_names(self) -> set[str]:
        """Answer the live agents."""
        return set(self.names)

    def observe(self, agent: AgentRecord) -> PaneObservation:
        """Answer an idle prompt."""
        return PaneObservation("idle")


def _gets(redis: Any) -> list[str]:
    read: list[str] = []
    redis.server.on_alone = lambda name, *rest: read.append(rest[0]) if name == "GET" else None
    return read


def _idle_kill_seams(monkeypatch: pytest.MonkeyPatch, retired: list[str]) -> None:
    """Put every idle agent at the kill threshold and stand in for the retire, drop and hive stop it triggers."""
    monkeypatch.setattr(tick, "IDLE_KILL_TICKS", 0)
    monkeypatch.setattr(tick, "ledger_probe", SimpleNamespace(holding=lambda *a: False))
    monkeypatch.setattr(automated_gc, "owned", lambda *a: False)
    monkeypatch.setattr(
        tick, "gate_log", SimpleNamespace(append=lambda *a: None, Row=SimpleNamespace(of=lambda *a, **k: a))
    )
    monkeypatch.setattr(
        tick, "_retire_or_stop", lambda slug, runtime, agent, why, store: not retired.append(agent.name)
    )
    monkeypatch.setattr(tick, "_drop", lambda *a, **k: ", task reopened")
    monkeypatch.setattr(tick, "_stop_hive", lambda slug, store, agent, why, dropped: dropped)


def _land(store: RedisStore, agent: AgentRecord, late: str) -> None:
    """Write the ``late`` value that keeps ``agent``, or nothing when it is empty."""
    if late == "wait":
        checks = {"kind": "checks", "target": "https://github.com/o/r/pull/7"}
        idle.declare_wait(store.redis, SLUG, agent.name, NOW + 3_600_000, "checks", NOW, on=checks)
    if late == "beat":
        idle.beat(store.redis, SLUG, agent.name, idle.WORKING, NOW)
    if late == "prompt":
        idle.prompted(store.redis, SLUG, agent.name, NOW)
    if late == "report":
        store.redis.set(reports.key(agent.hive), json.dumps({"names": [agent.name], "observed_at": NOW}))
    if late == "recovery":
        identity = resume._recovery_identity(store, SLUG, agent)
        record = {"state": "pending", "attempts": 0, "identity": identity}
        store.redis.hset(store.key(SLUG, resume.RECOVERY), agent.name, json.dumps(record))


def _land_after_load(monkeypatch: pytest.MonkeyPatch, store: RedisStore, agent: AgentRecord, late: str) -> None:
    """Make the pass's load land ``late`` right after it read its snapshot."""
    read = agent_reads.load

    def load(of: Any, slug: str) -> None:
        read(of, slug)
        _land(store, agent, late)

    monkeypatch.setattr(agent_reads, "load", load)


def _start(bus: Any, agent: AgentRecord) -> None:
    """Record on ``bus`` that a hive started ``agent``."""
    data = {"name": agent.name, "task": agent.task, "hive": "m1", "claim_key": "claim", "claim_revision": 1}
    execution_events.started(
        bus,
        Envelope(
            id=f"started-{agent.name}",
            type="execution.started",
            swarm=SLUG,
            entity="execution",
            key=agent.execution_id,
            version=agent.generation,
            time=NOW,
            author="m1",
            data=data,
        ),
    )


@pytest.mark.feature("swarm-tick-agents-reap")
@pytest.mark.parametrize("placement", ["unjoined", "projected", "missing", "disabled", "member"])
def test_the_pass_snapshot_answers_what_the_single_reads_answer(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, placement: str
) -> None:
    listed = _population(store, monkeypatch, placement)
    with scope.one_pass():
        scope.joined(store.redis)
        single = _answers(store, listed)
        with agent_reads.one_pass(store, SLUG):
            assert sorted(agent.name for agent in agent_reads.listed(store, SLUG)) == sorted(a.name for a in listed)
            agent_reads.load(store, SLUG)
            with monkeypatch.context() as counted:
                issued = _count(store.redis, counted)
                assert _answers(store, listed) == single
                assert issued == []
    remote, local, renamed, quiet = (single[agent.name] for agent in listed)
    assert (remote[0]["state"], remote[1]["state"], remote[2]["on"]) == ("pending", idle.WORKING, "reply:item")
    assert (local[0], local[1]["state"], local[2]["reason"]) == ({}, idle.IDLE, "checks")
    assert renamed[1:] == remote[1:]
    assert quiet == ({}, None, None)


@pytest.mark.feature("swarm-tick-agents-reap")
@pytest.mark.parametrize("population", [1, 16, 64])
@pytest.mark.parametrize("placement", ["unjoined", "projected"])
def test_reap_round_trips_stay_fixed_as_agents_grow(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, population: int, placement: str
) -> None:
    if placement == "projected":
        _join(store.redis, "m1")
    listed = [_agent(store) for _ in range(population)]
    rows = {agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name} for agent in listed}
    with scope.one_pass():
        scope.joined(store.redis)
        with monkeypatch.context() as counted:
            issued = _count(store.redis, counted)
            actions = agents._reap(SLUG, store, _Ledger(), _Absent(), rows, NOW + 1_000)
    assert actions == []
    assert len(issued) <= 12, issued


@pytest.mark.feature("swarm-tick-agents-reap")
def test_reap_judges_the_same_with_and_without_the_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(naming, "_mint", lambda: "a1b2c3")
    judged: list[Any] = []
    for batched in (True, False):
        fresh = RedisStore(StoreDouble())
        fresh.create(SwarmConfig(SLUG, ".", 2, 0, state="running"))
        listed = _population(fresh, monkeypatch, "projected")
        rows = {agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name} for agent in listed}
        ledger = _Ledger()
        with monkeypatch.context() as patched:
            if not batched:
                patched.setattr(agent_reads, "load", lambda store, slug: None)
            with scope.one_pass():
                actions = agents._reap(SLUG, fresh, ledger, _Absent(), rows, NOW + 1_000)
        judged.append((actions, ledger.updates, [(agent.name, agent.state) for agent in fresh.agents(SLUG)]))
    assert judged[0] == judged[1]


@pytest.mark.feature("swarm-tick-agents-reap")
def test_a_pass_lists_the_agents_once_for_lease_renewal_and_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BusConfig, "from_environ", lambda: SimpleNamespace(backend="nats"))
    listed = [AgentRecord("legacy", "eng", "t1"), AgentRecord("owned", "eng", "t2")]
    redis = MagicMock()
    redis.pipeline.return_value.__enter__.return_value.execute.return_value = ["owned", 1]
    fake = SimpleNamespace(agents=Mock(return_value=listed), refresh=Mock(), redis=redis, key=lambda *parts: parts)
    with agent_reads.one_pass(fake, SLUG):
        owned_leases.renew(fake, SLUG, listed[:1], 5)
        assert reconciler.admitted_agents(fake, SLUG, listed[:1]) == listed[1:]
    fake.agents.assert_called_once_with(SLUG)
    fake.refresh.assert_called_once_with(SLUG, "t2", "owned", 5)


@pytest.mark.feature("swarm-tick-agents-reap")
@pytest.mark.parametrize("population", [1, 64])
def test_live_agents_are_judged_from_the_snapshot_heartbeat_and_wait(store: RedisStore, population: int) -> None:
    listed = [_agent(store) for _ in range(population)]
    rows = {agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name} for agent in listed}
    with scope.one_pass():
        scope.joined(store.redis)
        for agent in listed:
            idle.beat(store.redis, SLUG, agent.name, idle.WORKING, NOW)
        read = _gets(store.redis)
        agents._reap(SLUG, store, _Ledger(), _Idle([a.name for a in listed]), rows, NOW + 1_000)
    assert [key for key in read if ":heartbeat:" in key or ":wait:" in key] == []
    assert {store.redis.get(store.key(SLUG, "pane-state", agent.name)) for agent in listed} == {"idle"}


@pytest.mark.feature("swarm-tick-agents-reap")
@pytest.mark.parametrize("late", ["", "wait", "beat", "prompt", "recovery"])
def test_a_value_landed_after_the_load_keeps_an_agent_at_the_idle_kill_threshold(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, late: str
) -> None:
    agent = replace(_agent(store), idle_ticks=3)
    retired: list[str] = []
    _idle_kill_seams(monkeypatch, retired)
    monkeypatch.setattr(outage, "read", lambda slug: {"past": {"ended_at": NOW, "evidence": []}})
    with scope.one_pass(), agent_reads.one_pass(store, SLUG):
        scope.joined(store.redis)
        agent_reads.listed(store, SLUG)
        agent_reads.load(store, SLUG)
        _land(store, agent, late)
        said = agents._watch_idle(SLUG, store, _Ledger(), _Idle([agent.name]), {}, agent, NOW + 1_000)
    assert retired == ([] if late else [agent.name])
    assert said == ([] if late else [f"stalled {agent.name}, task reopened"])
    if late in {"wait", "beat"}:
        assert [kept.idle_ticks for kept in store.agents(SLUG)] == [0]


@pytest.mark.feature("swarm-tick-agents-reap")
@pytest.mark.parametrize("late", ["", "recovery"])
def test_a_recovery_landed_after_the_load_keeps_a_lost_process(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, late: str
) -> None:
    agent = _agent(store)
    monkeypatch.setattr(tick, "_lost", lambda *a: [f"lost {agent.name}"])
    _land_after_load(monkeypatch, store, agent, late)
    rows = {agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name}}
    with scope.one_pass():
        said = agents._reap(SLUG, store, _Ledger(), _Absent(), rows, NOW + tick.STARTUP_GRACE_MS + 1)
    assert said == ([] if late else [f"lost {agent.name}"])


@pytest.mark.feature("swarm-tick-agents-reap")
@pytest.mark.parametrize("late", ["", "beat", "report"])
def test_a_report_or_beat_landed_after_the_load_keeps_an_agent_its_hive_did_not_list(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, late: str
) -> None:
    _join(store.redis, "m1")
    agent = _agent(store, "m1")
    store.redis.set(reports.key("m1"), json.dumps({"names": ["other"], "observed_at": NOW}))
    monkeypatch.setattr(tick, "_drop_remote", lambda *a: f"dropped {agent.name}")
    monkeypatch.setattr(tick, "_watch_remote", lambda *a: [])
    _land_after_load(monkeypatch, store, agent, late)
    rows = {agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name}}
    with scope.one_pass():
        said = agents._reap(SLUG, store, _Ledger(), _Absent(), rows, NOW + reports.STARTUP_MS)
    assert said == ([] if late else [f"dropped {agent.name}"])


@pytest.mark.feature("swarm-tick-agents-reap")
@pytest.mark.parametrize("late", ["", "prompt"])
def test_a_prompt_landed_after_the_load_keeps_an_agent_that_refused_content_or_is_stuck_or_handed_off(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, late: str
) -> None:
    agent = _agent(store)
    master = replace(agent, lane=MASTER, state="finished")
    failing = PaneObservation("idle", content_refusal=True, provider_error="API Error: 529")
    monkeypatch.setattr(tick, "content_refusal", SimpleNamespace(repeated=lambda *a: True))
    judging = agents._Reaping(SLUG, store, _Ledger(), _Absent(), {}, {agent.name}, NOW + 1_000)
    rows = {agent.task: {"claimed_by": agent.name}}
    with scope.one_pass(), agent_reads.one_pass(store, SLUG):
        agent_reads.listed(store, SLUG)
        agent_reads.load(store, SLUG)
        _land(store, agent, late)
        assert agents._refusal_due(SLUG, store, rows, agent, failing, NOW + 1_000) is (not late)
        assert agents._stuck_on_provider(SLUG, store, agent, failing, True, NOW + 1_000) is (not late)
        assert agents._grace_held(judging, master) is bool(late)


@pytest.mark.feature("swarm-tick-agents-reap")
@pytest.mark.parametrize("population", [1, 64])
def test_a_pass_on_a_real_bus_reads_hub_owned_agents_in_as_many_requests_whatever_their_number(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, population: int
) -> None:
    listed = [_agent(store) for _ in range(population)]
    bus = memory.open_bus(BusConfig())
    for agent in listed[1:] or listed:
        _start(bus, agent)
        store.redis.set(store.key(SLUG, "claim", agent.task), agent.name, px=tick.LEASE_MS)
    reads: list[int] = []
    states = bus.for_swarm(SLUG).state(execution_events.STARTS)
    answers = states.get_many
    monkeypatch.setattr(states, "get_many", lambda keys: reads.append(len(keys)) or answers(keys))
    monkeypatch.setattr(states, "get", Mock(side_effect=AssertionError("a start was read alone")))
    opened = SimpleNamespace(for_swarm=lambda slug: SimpleNamespace(state=lambda name: states), close=lambda: None)
    real = SimpleNamespace(from_environ=lambda: SimpleNamespace(backend="nats"))
    monkeypatch.setattr(reconciler, "BusConfig", real)
    monkeypatch.setattr(owned_leases, "BusConfig", real)
    monkeypatch.setattr(reconciler, "open_bus", lambda config: opened)
    assert reconciler.hub_started(SLUG, listed) == {agent.name for agent in listed[1:] or listed}
    rows = {agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name} for agent in listed}
    reads.clear()
    with scope.one_pass():
        scope.joined(store.redis)
        with monkeypatch.context() as counted:
            issued = _count(store.redis, counted)
            assert agents._reap(SLUG, store, _Ledger(), _Absent(), rows, NOW + 1_000) == []
    assert reads == [population]
    assert len(issued) <= 12, issued


@pytest.mark.feature("hub-starts-silent-bus")
@pytest.mark.parametrize("failure", ["TimeoutError", "ConnectionClosedError"])
def test_a_bus_that_gives_no_answer_to_the_start_records_reads_as_a_silent_store(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from nats import errors

    from scripts.storage.errors import StoreSilent

    closed: list[bool] = []
    states = SimpleNamespace(get_many=Mock(side_effect=getattr(errors, failure)))
    opened = SimpleNamespace(
        for_swarm=lambda slug: SimpleNamespace(state=lambda name: states), close=lambda: closed.append(True)
    )
    monkeypatch.setattr(reconciler, "BusConfig", SimpleNamespace(from_environ=lambda: SimpleNamespace(backend="nats")))
    monkeypatch.setattr(reconciler, "open_bus", lambda config: opened)
    with pytest.raises(StoreSilent, match="nats did not answer: nats: "):
        reconciler.hub_started(SLUG, [_agent(store)])
    assert closed == [True]
