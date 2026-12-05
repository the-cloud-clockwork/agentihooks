"""The recover outages tick step resumes pending owners after an outage from one fixed set of Redis reads per pass."""

import json
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import deliberate_exit, fencing, idle, outage, resume
from scripts.swarm.store import RedisStore
from scripts.tick import registry as tick_registry
from tests.swarm.test_outage_resume import rows_of
from tests.tick.steps.test_track_outages import (
    MINUTE,
    NOW,
    ROUND_TRIPS,
    _authority,
    _counted,
    _keyspace,
    _owners,
    _record,
    _swarm,
)

HELD = "its pane holds input"


@pytest.fixture(autouse=True)
def outage_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keeps outage records in the test folder, holding one provider outage that ended before the pass."""
    monkeypatch.setattr(outage, "HOME", tmp_path)
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    outage.observe("sw", "provider", ["provider unavailable"], MINUTE)
    outage.observe("sw", "provider", [], 9 * MINUTE)


def _fixed_state(store: RedisStore) -> tuple[Any, Any, dict[str, Any], dict[str, Any], list[str]]:
    """Nine owners with pending recovery records covering every recovery gate and outcome, with the pass rows, the
    recovery records the pass must leave and the actions it must report.

    The first works in its pane; the second holds its claim in the fencing claims section and idles; the third has
    typed input waiting; the fourth spent its attempts; the fifth exited deliberately; the sixth lost its claim key to
    another agent; the seventh carries the identity of a claim it no longer holds; the eighth was attempted this pass;
    the ninth finished its task."""
    ledger, runtime, agents = _owners(store, 9)
    working, fenced, typed, spent, exited, displaced, stale, attempted, finished = agents
    runtime.statuses[working.name] = idle.WORKING
    fencing.write(store, "sw", lambda doc: doc["claims"].update({fenced.task: _authority(fenced)}))
    runtime.inputs[typed.name] = "half typed reply"
    deliberate_exit.record(store, "sw", exited.name, NOW)
    store.redis.set(store.key("sw", "claim", displaced.task), "another-agent")
    rows = rows_of(ledger)
    rows[finished.task]["done"] = True
    records = {agent.name: _record(agent, 0, "pending") for agent in agents}
    records[fenced.name] = _record(fenced, 1, "pending")
    records[spent.name]["attempts"] = resume.RECOVERY_ATTEMPTS
    records[stale.name] = _record(stale, 1, "pending")
    records[attempted.name]["last_at"] = NOW
    key = store.key("sw", resume.RECOVERY)
    for name, record in records.items():
        store.redis.hset(key, name, json.dumps(record))
    expected = {
        **records,
        working.name: {**records[working.name], "state": "done"},
        fenced.name: {**records[fenced.name], "attempts": 1, "last_at": NOW, "state": "done"},
        typed.name: {**records[typed.name], "blocked": HELD},
    }
    return ledger, runtime, rows, expected, [f"outage resume for {fenced.name}"]


def _held_pass(count: int, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The round trips of a pass over ``count`` pending owners whose panes hold typed input."""
    store = _swarm()
    ledger, runtime, agents = _owners(store, count)
    key = store.key("sw", resume.RECOVERY)
    for agent in agents:
        runtime.inputs[agent.name] = "half typed reply"
        store.redis.hset(key, agent.name, json.dumps(_record(agent, 0, "pending")))
    rows = rows_of(ledger)
    with monkeypatch.context() as counting:
        issued = _counted(store.redis, counting)
        assert resume.recover_outages("sw", store, ledger, runtime, rows, NOW) == []
    assert [json.loads(raw).get("blocked") for raw in store.redis.hvals(key)] == [HELD] * count
    return issued


@pytest.mark.feature("swarm-tick-agents-recover-outages")
def test_recover_outages() -> None:
    """The recover outages step runs in the agents group on the listed agents and the pass rows."""
    agents = import_module("scripts.tick.steps.agents")
    found = {step.name: step for step in tick_registry.steps()}["recover outages"]
    assert (found.group, found.needs, found.reads) == ("agents", agents.LISTED, agents.ROWS)


@pytest.mark.feature("swarm-tick-agents-recover-outages")
def test_a_pass_recovers_only_the_owners_its_gates_admit() -> None:
    """Over a fixed Redis state the pass changes no key but the recovery hash, which ends as each owner's pane, claim,
    attempts and deliberate exit require, and reports one resume."""
    store = _swarm()
    ledger, runtime, rows, expected, actions = _fixed_state(store)
    key = store.key("sw", resume.RECOVERY)
    before = _keyspace(store.redis)
    before.pop(key)

    assert resume.recover_outages("sw", store, ledger, runtime, rows, NOW) == actions

    after = _keyspace(store.redis)
    recorded = after.pop(key, {})
    assert after == before
    assert {name: json.loads(raw) for name, raw in recorded.items()} == expected


@pytest.mark.feature("swarm-tick-agents-recover-outages")
def test_an_owner_whose_claim_moves_during_the_pass_is_left_as_it_was() -> None:
    """An owner whose claim moves to another agent while the pass resumes an earlier owner keeps its recovery record
    and is not resumed."""
    store = _swarm()
    ledger, runtime, agents = _owners(store, 2)
    key = store.key("sw", resume.RECOVERY)
    records = {agent.name: _record(agent, 0, "pending") for agent in agents}
    for name, record in records.items():
        store.redis.hset(key, name, json.dumps(record))
    nudged: list[str] = []
    nudge = runtime.nudge

    def moving(agent: Any, text: str) -> Any:
        nudged.append(agent.name)
        for other in agents:
            if other.name != agent.name:
                store.redis.set(store.key("sw", "claim", other.task), "another-agent")
        return nudge(agent, text)

    runtime.nudge = moving

    assert resume.recover_outages("sw", store, ledger, runtime, rows_of(ledger), NOW) == [
        f"outage resume for {name}" for name in nudged
    ]
    moved = [agent.name for agent in agents if agent.name not in nudged]
    assert len(nudged) == len(moved) == 1
    assert json.loads(store.redis.hget(key, moved[0])) == records[moved[0]]


@pytest.mark.feature("swarm-tick-agents-recover-outages")
def test_pending_owners_take_the_same_reads_however_many_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass over held pending owners makes a fixed few Redis reads at any owner count and one recovery write each."""
    few = _held_pass(2, monkeypatch)
    many = _held_pass(8, monkeypatch)
    reads = [[issued for issued in trips if issued != "HSET"] for trips in (few, many)]

    assert len(reads[0]) == len(reads[1]), reads
    assert len(reads[1]) <= ROUND_TRIPS, reads[1]
    assert (few.count("HSET"), many.count("HSET")) == (2, 8)


@pytest.mark.feature("swarm-tick-agents-recover-outages")
@pytest.mark.parametrize(
    ("state", "changed"),
    [
        ("absent", -1),
        ("pending", -1),
        ("done", -1),
        ("exhausted", -1),
        ("exhausted", 0),
        ("exhausted", 1),
        ("exhausted", 2),
        ("exhausted", 3),
        ("exhausted", 4),
    ],
)
def test_exhausted_recovery_matches_the_current_claim_identity(state: str, changed: int) -> None:
    from scripts.swarm.store import AgentRecord

    store = _swarm()
    agent = AgentRecord("owner", "eng", "t1", seat="eng-1@sw", execution_id="execution", generation=2)
    fencing.write(store, "sw", lambda doc: doc["claims"].update({agent.task: _authority(agent)}))
    if state != "absent":
        record = _record(agent, 1, state)
        if changed >= 0:
            record["identity"][changed] = "other"
        store.redis.hset(store.key("sw", resume.RECOVERY), agent.name, json.dumps(record))
    assert resume.recovery_exhausted(store, "sw", agent) is (state == "exhausted" and changed == -1)


@pytest.mark.feature("swarm-tick-agents-recover-outages")
@pytest.mark.parametrize("state", ["absent", "done", "exhausted", "spent", "stale"])
def test_unrecoverable_records_produce_no_owner_or_write(state: str) -> None:
    store = _swarm()
    ledger, runtime, agents = _owners(store, 1)
    agent = agents[0]
    if state != "absent":
        record = _record(agent, 1 if state == "stale" else 0, "pending" if state in {"spent", "stale"} else state)
        record["attempts"] = resume.RECOVERY_ATTEMPTS if state == "spent" else 0
        store.redis.hset(store.key("sw", resume.RECOVERY), agent.name, json.dumps(record))
    before = _keyspace(store.redis)
    assert resume.recover_outages("sw", store, ledger, runtime, rows_of(ledger), NOW) == []
    assert _keyspace(store.redis) == before


@pytest.mark.feature("swarm-tick-agents-recover-outages")
@pytest.mark.parametrize("state", [idle.IDLE, idle.WORKING])
def test_recovered_owner_discards_its_previous_blocker(state: str) -> None:
    store = _swarm()
    ledger, runtime, agents = _owners(store, 1)
    agent = agents[0]
    runtime.statuses[agent.name] = state
    record = {**_record(agent, 0, "pending"), "blocked": "previous typed input"}
    key = store.key("sw", resume.RECOVERY)
    store.redis.hset(key, agent.name, json.dumps(record))
    actions = resume.recover_outages("sw", store, ledger, runtime, rows_of(ledger), NOW)
    expected = {
        **_record(agent, 0, "done"),
        "attempts": 1 if state == idle.IDLE else 0,
        "last_at": NOW if state == idle.IDLE else 0,
    }
    assert json.loads(store.redis.hget(key, agent.name)) == expected
    assert actions == ([f"outage resume for {agent.name}"] if state == idle.IDLE else [])
