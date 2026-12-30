"""The verify step lists the agents once inside the reap agent snapshot pass, the herdr runtime reads every managed
agent's transport record in one batch per swarm, and verify writes every live binding report in one write, so their
round trips stay fixed as the agent count grows and their outcomes match the single reads."""

import json
from dataclasses import asdict, replace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import terminate_agent
from scripts.codex_session import supervisor
from scripts.codex_session.binding import CONNECTED, BindingStore, TransportRecord
from scripts.hive import scope
from scripts.swarm import agent_reads, fencing, idle, live_binding, runtime, tick
from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import observe

pytestmark = pytest.mark.unit

SLUG, OTHER = "fixture", "second"
NOW = 1_800_000_000_000


def _fresh(records: bool) -> RedisStore:
    """Return a swarm store in the document or the records fencing layout."""
    from tests.store_double import StoreDouble

    result = RedisStore(StoreDouble())
    result.create(SwarmConfig(SLUG, ".", 2, 0, state="running"))
    if records:
        fencing.migrate_records(result, SLUG, writers_upgraded=True)
    return result


@pytest.fixture(params=[False, True], ids=["document", "records"])
def store(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> RedisStore:
    """Return a swarm store in either fencing layout, judged from no hive."""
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
    population = _transport_population(store)
    for agent in population:
        assert live_binding.transports(store, [agent]) == {agent.name: live_binding.transport(store, agent)}
    distinct = population[:5]
    single = {agent.name: live_binding.transport(store, agent) for agent in distinct}
    assert live_binding.transports(store, distinct) == single
    assert [name for name, record in single.items() if record is not None] == [distinct[0].name, distinct[1].name]
    assert live_binding.transports(store, []) == {}


@pytest.mark.feature("swarm-tick-observe-verify")
@pytest.mark.parametrize("kind", ["alias", "legacy", "unknown"])
def test_transport_batch_preserves_name_fallbacks(store: RedisStore, kind: str) -> None:
    agent = _managed(store, SLUG, 1)
    _bind(store, SLUG, agent)
    name = {"alias": "verify-alias", "legacy": f"{SLUG}-eng-91", "unknown": "unregistered"}[kind]
    if kind == "alias":
        store.names.alias(name, agent.name)
    found = replace(agent, name=name)
    assert live_binding.transports(store, [found]) == {name: live_binding.transport(store, found)}


def _matching(agent: AgentRecord) -> dict[str, Any]:
    """The facts a runtime observes for an agent that runs as assigned."""
    return {**live_binding.assignment(agent), "hooks": True}


def _verified(store: RedisStore) -> tuple[dict[str, AgentRecord], dict[str, dict[str, Any]]]:
    """Agents verify judges differently, by role, and the facts the runtime observes for them."""
    roles = {
        "matching": _agent(store, SLUG, 1),
        "retiring": _agent(store, SLUG, 2, state="retiring"),
        "mismatched": _agent(store, SLUG, 3),
        "elsewhere": _agent(store, SLUG, 4, hive="m1"),
        "unbound": _agent(store, SLUG, 5),
    }
    idle.beat(store.redis, SLUG, roles["elsewhere"].name, idle.WORKING, NOW)
    facts = {role: _matching(agent) for role, agent in roles.items() if role != "unbound"}
    facts["mismatched"]["effort"] = "low"
    facts["elsewhere"] = {"process": False}
    return roles, {roles[role].name: fact for role, fact in facts.items()}


def _named(value: Any, roles: dict[str, AgentRecord]) -> Any:
    """``value`` with every agent name written as its role, so two stores' outcomes compare."""
    text = json.dumps(value, sort_keys=True)
    for role, agent in roles.items():
        text = text.replace(agent.name, role)
    return json.loads(text)


@pytest.mark.feature("swarm-tick-observe-verify")
def test_verify(monkeypatch: pytest.MonkeyPatch) -> None:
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
    kept = ("matching", "retiring", "elsewhere", "unbound")
    assert {role: states.get(role) for role in kept} == dict.fromkeys(kept, "working")
    assert retired == ["mismatched"]


@pytest.mark.feature("swarm-tick-observe-verify")
@pytest.mark.parametrize("late", [True, False])
def test_a_heartbeat_landed_after_the_snapshot_keeps_an_agent_another_hive_runs(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    agent = _agent(store, SLUG, 1, hive="m1")
    rows = {agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name}}
    retired: list[str] = []
    monkeypatch.setattr(
        tick, "_retire_or_stop", lambda slug, runtime, found, why, store: not retired.append(found.name)
    )
    monkeypatch.setattr(tick, "_drop", lambda *a, **k: "")
    monkeypatch.setattr(tick, "_stop_hive", lambda slug, store, found, why, dropped: dropped)
    read = agent_reads.load

    def load(of: Any, slug: str) -> None:
        read(of, slug)
        if late:
            idle.beat(store.redis, SLUG, agent.name, idle.WORKING, NOW)

    monkeypatch.setattr(agent_reads, "load", load)
    with scope.one_pass():
        actions = observe._verify(SLUG, store, _Ledger(), _Runtime({agent.name: {"process": False}}), rows, NOW)
    assert retired == ([] if late else [agent.name])
    assert actions == ([] if late else [f"retired {agent.name} after mismatched process"])
    assert store.redis.hexists(store.key(SLUG, "live-bindings"), agent.name) is not late


@pytest.mark.feature("swarm-tick-observe-verify")
def test_an_expired_snapshot_heartbeat_does_not_keep_a_mismatched_agent(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = _agent(store, SLUG, 1, hive="m1")
    rows = {agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name}}
    retired: list[str] = []
    monkeypatch.setattr(
        tick, "_retire_or_stop", lambda slug, runtime, found, why, store: not retired.append(found.name)
    )
    monkeypatch.setattr(tick, "_drop", lambda *a, **k: "")
    monkeypatch.setattr(tick, "_stop_hive", lambda slug, store, found, why, dropped: dropped)
    read = agent_reads.load
    idle.beat(store.redis, SLUG, agent.name, idle.WORKING, NOW)

    def load(of: Any, slug: str) -> None:
        read(of, slug)
        idle.beat(store.redis, SLUG, agent.name, idle.WORKING, 1)

    monkeypatch.setattr(agent_reads, "load", load)
    with scope.one_pass():
        actions = observe._verify(SLUG, store, _Ledger(), _Runtime({agent.name: {"process": False}}), rows, NOW)
    assert retired == [agent.name]
    assert actions == [f"retired {agent.name} after mismatched process"]


@pytest.mark.feature("swarm-tick-observe-verify")
@pytest.mark.parametrize("flush_fails", [False, True])
def test_the_reports_judged_before_a_failing_agent_are_stored(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, flush_fails: bool
) -> None:
    listed = [_agent(store, SLUG, index) for index in range(2)]
    rows = {agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name} for agent in listed}
    single, judged = live_binding.record, list[str]()

    def record(of: Any, slug: str, agent: AgentRecord, *rest: Any) -> dict[str, Any]:
        if judged:
            raise RuntimeError(agent.name)
        judged.append(agent.name)
        return single(of, slug, agent, *rest)

    def write(*args: Any) -> None:
        raise OSError("report store unavailable")

    monkeypatch.setattr(live_binding, "record", record)
    if flush_fails:
        monkeypatch.setattr(live_binding, "write", write)
    bound = _Runtime({agent.name: _matching(agent) for agent in listed})
    with pytest.raises(RuntimeError, match=listed[1].name), scope.one_pass():
        observe._verify(SLUG, store, _Ledger(), bound, rows, NOW)
    if not flush_fails:
        assert list(store.redis.hgetall(store.key(SLUG, "live-bindings"))) == judged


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
def test_verify_fresh_check_is_registered_and_passes() -> None:
    from scripts.feature_checks import verify_batched
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["verify-batched-reads"] is verify_batched.batched_reads
    assert verify_batched.batched_reads()


@pytest.mark.feature("swarm-tick-observe-verify")
def test_verify_fresh_check_rejects_per_agent_report_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import verify_batched

    def write(store: Any, slug: str, pending: dict[str, str]) -> None:
        for name, report in pending.items():
            store.redis.hset(store.key(slug, "live-bindings"), mapping={name: report})

    monkeypatch.setattr(live_binding, "write", write)
    assert not verify_batched.batched_reads()


@pytest.mark.feature("swarm-tick-observe-verify")
def test_verify_fresh_check_rejects_a_skipped_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import verify_batched

    monkeypatch.setattr(observe, "_verify", lambda *args, **kwargs: [])
    assert not verify_batched.batched_reads()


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


@pytest.mark.feature("seat-take-reads-hook-beat")
@pytest.mark.parametrize("reported", [False, True])
@pytest.mark.parametrize("age", [1, 120_000, None])
@pytest.mark.parametrize("hive", ["", "home"])
def test_verify_never_stops_a_master_with_a_fresh_own_beat(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, reported: bool, age: int | None, hive: str
) -> None:
    from typing import cast

    from scripts.swarm.store import MASTER

    monkeypatch.setenv("AGENTIHOOKS_MASTER_FALLBACK_MINUTES", "2")
    name = cast(Any, store).next_name(SLUG, MASTER)
    agent = store.start_execution(
        SLUG, AgentRecord(name, MASTER, MASTER, seat=f"master@{SLUG}", hive=hive, state="working", started_at=1)
    )
    store.seats.occupy(agent.seat, name, 1)
    if age is not None:
        key = idle.key(SLUG, "heartbeat", name, f"{scope.root(hive)}:swarm")
        store.redis.set(key, json.dumps({"state": idle.WORKING, "at": NOW - age}))
    facts = {name: {"process": False, "reason": "process id differs"}} if reported else {}
    runtime = _Runtime(facts)
    retire, stop = Mock(return_value=True), Mock(return_value="")
    monkeypatch.setattr(tick, "_retire_or_stop", retire)
    monkeypatch.setattr(tick, "_stop_hive", stop)
    monkeypatch.setattr(tick, "_drop", lambda *args, **kwargs: "")
    with scope.one_pass():
        actions = observe._verify(SLUG, store, _Ledger(), runtime, {}, NOW)
    if age == 1 or not reported:
        assert actions == []
        retire.assert_not_called()
        stop.assert_not_called()
        assert store.seats.occupant(agent.seat).occupant == name
        assert next(record for record in store.agents(SLUG) if record.name == name).state == "working"
    else:
        retire.assert_called_once()
        stop.assert_called_once()
        assert any(f"retired {name} after mismatched process" in action for action in actions)
