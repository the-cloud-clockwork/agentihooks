"""The verify step lists the agents once inside the reap agent snapshot pass, the herdr runtime reads every managed
agent's transport record in one batch per swarm, and verify writes every live binding report in one write, so their
round trips stay fixed as the agent count grows and their outcomes match the single reads."""

import json
from dataclasses import asdict, replace
from typing import Any
from unittest.mock import Mock

import fakeredis
import pytest

from scripts import terminate_agent
from scripts.codex_session import supervisor
from scripts.codex_session.binding import CONNECTED, BindingStore, TransportRecord
from scripts.hive import scope
from scripts.swarm import agent_reads, fencing, live_binding, runtime
from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import observe

pytestmark = pytest.mark.unit

SLUG, OTHER = "fixture", "second"
NOW = 1_800_000_000_000


def _fresh(records: bool) -> RedisStore:
    """Return a fakeredis swarm store in the document or the records fencing layout."""
    result = RedisStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))
    result.create(SwarmConfig(SLUG, ".", 2, 0, state="running"))
    if records:
        fencing.migrate_records(result, SLUG, writers_upgraded=True)
    return result


@pytest.fixture(params=[False, True], ids=["document", "records"])
def store(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> RedisStore:
    """Return a fakeredis swarm store in either fencing layout, judged from no hive."""
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_BUS", raising=False)
    return _fresh(request.param)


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


class _Runtime:
    """A runtime that binds the agents its facts name, lists them live and retires each agent at once."""

    def __init__(self, facts: dict[str, dict[str, Any]]) -> None:
        self.facts = facts
        self.retired: list[str] = []

    def bindings(self, agents: list[AgentRecord]) -> dict[str, Any]:
        """Answer the facts of each listed agent the runtime binds."""
        return {agent.name: dict(self.facts[agent.name]) for agent in agents if agent.name in self.facts}

    def live_names(self) -> set[str]:
        """Answer every bound agent live."""
        return set(self.facts)

    def retire(self, agent: AgentRecord, homes: Any = ()) -> bool:
        """Record the retirement and answer it done."""
        self.retired.append(agent.name)
        return True

    def refusal(self, agent: AgentRecord) -> dict[str, Any]:
        """Answer no refusal."""
        return {}


def _count(redis: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record every command and every pipeline execute issued on ``redis``."""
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


def _agent(store: RedisStore, slug: str, index: int, **fields: Any) -> AgentRecord:
    """Start agent ``index`` of ``slug`` on its own seat with a full assignment."""
    record = AgentRecord(
        store.next_name(slug, "eng"),
        "eng",
        f"task-{slug}-{index}",
        harness="claude",
        profile="engineer",
        model="opus",
        effort="high",
        account="acct",
        seat=f"eng-{index}@{slug}",
        started_at=NOW,
    )
    return store.start_execution(slug, replace(record, **fields))


def _managed(store: RedisStore, slug: str, index: int) -> AgentRecord:
    """Start a managed app server agent of ``slug``."""
    return _agent(store, slug, index, harness="codex", transport=APP_SERVER_TRANSPORT)


def _bind(store: RedisStore, slug: str, agent: AgentRecord) -> TransportRecord:
    """Reserve and connect the agent's transport record, its server process alive."""
    bindings = BindingStore(store)
    record = bindings.reserve(
        slug,
        TransportRecord(
            agent.execution_id,
            agent.generation,
            agent.seat,
            agent.name,
            agent.task,
            f"unix:///run/managed/{agent.name}.sock",
            server_pid=123,
            server_start_identity=456,
            thread_id="thread",
        ),
    )
    bindings.put(slug, replace(record, state=CONNECTED))
    return record


def _transport_population(store: RedisStore) -> list[AgentRecord]:
    """Agents whose transport reads differ: bound in each swarm, unbound, a foreign record, a pane agent, then a
    stale execution, a moved seat and a newer generation of the bound agents."""
    store.create(SwarmConfig(OTHER, ".", 2, 0, state="running"))
    bound, other = _managed(store, SLUG, 1), _managed(store, OTHER, 1)
    _bind(store, SLUG, bound)
    _bind(store, OTHER, other)
    unbound, foreign = _managed(store, SLUG, 2), _managed(store, SLUG, 3)
    record = _bind(store, SLUG, foreign)
    moved = replace(record, agent_name=bound.name)
    store.redis.hset(store.key(SLUG, "codex-transport"), moved.execution_id, json.dumps(asdict(moved)))
    pane = _agent(store, SLUG, 4)
    stale = replace(bound, execution_id="gone")
    reseated = replace(other, seat=f"eng-9@{OTHER}")
    newer = replace(bound, generation=bound.generation + 1)
    return [bound, other, unbound, foreign, pane, stale, reseated, newer]


@pytest.mark.feature("swarm-tick-observe-verify")
def test_batched_transport_reads_answer_what_the_single_reads_answer(store: RedisStore) -> None:
    batched: Any = live_binding
    population = _transport_population(store)
    for agent in population:
        assert batched.transports(store, [agent]) == {agent.name: live_binding.transport(store, agent)}
    distinct = population[:5]
    single = {agent.name: live_binding.transport(store, agent) for agent in distinct}
    assert batched.transports(store, distinct) == single
    assert [name for name, record in single.items() if record is not None] == [distinct[0].name, distinct[1].name]
    assert batched.transports(store, []) == {}


def _matching(agent: AgentRecord) -> dict[str, Any]:
    """The facts a runtime observes for an agent that runs as assigned."""
    return {**live_binding.assignment(agent), "hooks": True}


def _verified(store: RedisStore) -> tuple[dict[str, AgentRecord], dict[str, dict[str, Any]]]:
    """Agents verify judges differently, by role, and the facts the runtime observes for them."""
    roles = {
        "matching": _agent(store, SLUG, 1),
        "retiring": _agent(store, SLUG, 2, state="retiring"),
        "mismatched": _agent(store, SLUG, 3),
        "acknowledging": _agent(store, SLUG, 4),
        "unbound": _agent(store, SLUG, 5),
    }
    store.redis.hset(store.key(SLUG, "launches"), roles["acknowledging"].name, json.dumps({"state": "launching"}))
    facts = {role: _matching(agent) for role, agent in roles.items() if role != "unbound"}
    facts["mismatched"]["effort"] = "low"
    return roles, {roles[role].name: fact for role, fact in facts.items()}


def _named(value: Any, roles: dict[str, AgentRecord]) -> Any:
    """``value`` with every agent name written as its role, so two stores' outcomes compare."""
    text = json.dumps(value, sort_keys=True)
    for role, agent in roles.items():
        text = text.replace(agent.name, role)
    return json.loads(text)


@pytest.mark.feature("swarm-tick-observe-verify")
def test_verify_judges_the_same_with_and_without_the_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_BUS", raising=False)
    judged: list[Any] = []
    for batched in (True, False):
        fresh = _fresh(False)
        roles, facts = _verified(fresh)
        rows = {
            agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name} for agent in roles.values()
        }
        ledger, bound = _Ledger(), _Runtime(facts)
        with monkeypatch.context() as patched:
            if not batched:
                patched.setattr(agent_reads, "load", lambda store, slug: None)
            with scope.one_pass():
                actions = observe._verify(SLUG, fresh, ledger, bound, rows, NOW)
        reports = {
            name: json.loads(raw)["state"]
            for name, raw in fresh.redis.hgetall(fresh.key(SLUG, "live-bindings")).items()
        }
        states = {agent.name: agent.state for agent in fresh.agents(SLUG)}
        judged.append(_named((actions, ledger.updates, states, reports, bound.retired), roles))
    assert judged[0] == judged[1]
    actions, _, states, reports, retired = judged[0]
    assert [action.split(",")[0] for action in actions] == ["retired mismatched after mismatched effort"]
    assert reports == {"matching": "matching", "retiring": "matching", "mismatched": "mismatched"}
    assert {role: states.get(role) for role in ("matching", "retiring", "acknowledging", "unbound")} == dict.fromkeys(
        ("matching", "retiring", "acknowledging", "unbound"), "working"
    )
    assert retired == ["mismatched"]


@pytest.mark.feature("swarm-tick-observe-verify")
@pytest.mark.parametrize("population", [1, 16, 64])
def test_verify_round_trips_stay_fixed_as_agents_grow(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, population: int
) -> None:
    listed = [_agent(store, SLUG, index) for index in range(population)]
    rows = {agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name} for agent in listed}
    bound = _Runtime({agent.name: _matching(agent) for agent in listed})
    with scope.one_pass():
        scope.joined(store.redis)
        with monkeypatch.context() as counted:
            issued = _count(store.redis, counted)
            actions = observe._verify(SLUG, store, _Ledger(), bound, rows, NOW)
    assert actions == []
    assert len(store.redis.hgetall(store.key(SLUG, "live-bindings"))) == population
    assert len(issued) <= 12, issued


@pytest.mark.feature("swarm-tick-observe-verify")
@pytest.mark.parametrize("population", [1, 16, 64])
def test_runtime_binding_reads_stay_fixed_as_managed_agents_grow(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, population: int
) -> None:
    agents = [_managed(store, SLUG, index) for index in range(population)]
    for agent in agents:
        _bind(store, SLUG, agent)
    monkeypatch.setattr(supervisor, "start_time", lambda pid: 456 if pid == 123 else None)
    monkeypatch.setattr(runtime, "connect", lambda: store)
    monkeypatch.setattr("scripts.herdr_panes.load", lambda environ: [])
    monkeypatch.setattr(live_binding, "read", Mock(return_value={"process": True}))
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    runner = runtime.HerdrRuntime(herdr=Mock())
    with monkeypatch.context() as counted:
        issued = _count(store.redis, counted)
        facts = runner.bindings(agents)
        bound = list(issued)
        live = runner.live_names()
    assert facts == {agent.name: {"process": True} for agent in agents}
    assert live >= {agent.name for agent in agents}
    assert len(bound) <= 12, bound
    assert len(issued) - len(bound) <= 12, issued[len(bound) :]
