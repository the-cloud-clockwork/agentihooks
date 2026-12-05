"""The reap step reads every listed agent's launch, recovery, heartbeat and wait values in one batched snapshot per
pass, the single reads answer from that snapshot what they answer from Redis, and the step's round trips stay fixed
as the agent count grows."""

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import fakeredis
import pytest

from scripts.events.config import BusConfig
from scripts.hive import auth, scope
from scripts.hub import owned_leases, reconciler
from scripts.swarm import agent_reads, fencing, idle, naming, resume, tick
from scripts.swarm.naming import NameRegistry
from scripts.swarm.pane import PaneObservation
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import agents, observe

pytestmark = pytest.mark.unit

SLUG = "fixture"
NOW = 1_800_000_000_000


@pytest.fixture(params=[False, True], ids=["document", "records"])
def store(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> RedisStore:
    """Return a fakeredis swarm store in either fencing layout, judged from no hive."""
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_BUS", raising=False)
    monkeypatch.setenv("SWARM_HOST_PROJECTION_ENABLED", "true")
    result = RedisStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))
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
    launches = {remote.name: tick.ACKNOWLEDGING, local.name: "launching", renamed.name: "working"}
    for name, state in launches.items():
        store.redis.hset(store.key(SLUG, "launches"), name, json.dumps({"state": state}))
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
            observe._acknowledging(SLUG, store, agent),
            resume._recovery_record(store, SLUG, agent),
            idle.heartbeat(store.redis, SLUG, agent.name),
            idle.wait(store.redis, SLUG, agent.name),
        )
        for agent in listed
    }


def _count(redis: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    issued: list[Any] = []
    direct = redis.execute_command
    opened = redis.pipeline

    def command(*args: Any, **kwargs: Any) -> Any:
        issued.append(args[0])
        return direct(*args, **kwargs)

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = opened(*args, **kwargs)
        run = pipe.execute

        def execute(*inner: Any, **options: Any) -> Any:
            issued.append(tuple(entry[0][0] for entry in pipe.command_stack))
            return run(*inner, **options)

        monkeypatch.setattr(pipe, "execute", execute)
        return pipe

    monkeypatch.setattr(redis, "execute_command", command)
    monkeypatch.setattr(redis, "pipeline", pipeline)
    return issued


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
    assert (remote[0], remote[1]["state"], remote[2]["state"], remote[3]["on"]) == (
        True,
        "pending",
        idle.WORKING,
        "reply:item",
    )
    assert (local[0], local[1], local[2]["state"], local[3]["reason"]) == (True, {}, idle.IDLE, "checks")
    assert renamed[2:] == remote[2:]
    assert quiet == (False, {}, None, None)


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
    monkeypatch.setattr(naming, "_mint", lambda: "a1b2c3")
    judged: list[Any] = []
    for batched in (True, False):
        fresh = RedisStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))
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
    fake = SimpleNamespace(agents=Mock(return_value=listed), refresh=Mock())
    with agent_reads.one_pass(fake, SLUG):
        owned_leases.renew(fake, SLUG, listed[:1], 5)
        assert reconciler.admitted_agents(fake, SLUG, listed[:1]) == listed[1:]
    fake.agents.assert_called_once_with(SLUG)
    fake.refresh.assert_called_once_with(SLUG, "t2", "owned", 5)
