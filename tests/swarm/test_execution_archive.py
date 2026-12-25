import json
from collections.abc import Callable
from dataclasses import asdict, fields, replace
from typing import Any
from unittest.mock import MagicMock

import pytest

from scripts.events import state
from scripts.swarm import fencing
from scripts.swarm.execution import ExecutionRegistry
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.swarm.external_archive import externalize


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("fixture", "agentihooks", 1, 0))
    return store


def started(store, seat, previous=""):
    return store.start_execution(
        "fixture", AgentRecord(store.next_name("fixture", "eng"), "eng", "task", seat=seat), previous
    )


def history(store):
    first = started(store, "eng-1@fixture")
    store.drop_agent("fixture", first.name)
    second = started(store, "eng-1@fixture", first.execution_id)
    store.drop_agent("fixture", second.name)
    third = started(store, "eng-1@fixture", second.execution_id)
    other = started(store, "eng-2@fixture")
    store.drop_agent("fixture", other.name)
    return first, second, third, other


def section(store, name):
    return fencing.read(store, "fixture")[name]


def test_archive_moves_only_rows_no_live_reader_returns(store):
    first, second, third, other = history(store)
    registry = store.execution_registry
    agents = registry.agents("fixture")
    records = sorted(registry.records("fixture"), key=lambda a: a.execution_id)

    assert registry.archive("fixture") == 3

    assert set(section(store, "executions")) == {third.execution_id}
    assert set(section(store, "archive")) == {first.execution_id, second.execution_id, other.execution_id}
    assert registry.agents("fixture") == agents
    assert registry.occupants("fixture") == {"eng-1@fixture": store.execution("fixture", third.execution_id)}
    assert sorted(registry.records("fixture"), key=lambda a: a.execution_id) == records
    assert store.execution("fixture", first.execution_id).name == first.name
    assert registry.managed("fixture", second.name)
    assert not registry.managed("fixture", "nobody@fixture")
    assert registry.archive("fixture") == 0


@pytest.mark.feature("swarm-archive-terminal-head")
def test_archive_moves_a_terminal_head_with_no_newer_generation(store):
    agent = started(store, "eng-9@fixture")
    store.drop_agent("fixture", agent.name)
    registry = store.execution_registry

    assert registry.archive("fixture") == 1

    assert agent.execution_id not in section(store, "executions")
    assert agent.execution_id in section(store, "archive")
    assert store.execution("fixture", agent.execution_id).state == "ended"
    assert registry.occupants("fixture") == {}


@pytest.mark.feature("swarm-archive-stale-generations-of-a-listed-name")
def test_archive_moves_older_generations_of_a_name_that_stays_listed(store):
    name = store.next_name("fixture", "eng")
    agent = AgentRecord(name, "eng", "task", seat="eng-1@fixture")
    one = store.start_execution("fixture", agent)
    store.drop_agent("fixture", name)
    two = store.start_execution("fixture", agent, one.execution_id)
    store.drop_agent("fixture", name)
    three = store.start_execution("fixture", agent, two.execution_id)
    registry = store.execution_registry

    assert registry.archive("fixture") == 2

    assert set(section(store, "executions")) == {three.execution_id}
    assert set(section(store, "archive")) == {one.execution_id, two.execution_id}
    assert registry.occupants("fixture") == {"eng-1@fixture": store.execution("fixture", three.execution_id)}


@pytest.mark.feature("swarm-archive-keeps-listed-head")
def test_archive_keeps_a_listed_head_that_is_ended(store):
    name = store.next_name("fixture", "eng")
    agent = AgentRecord(name, "eng", "task", seat="eng-9@fixture")
    older = store.start_execution("fixture", agent)
    store.drop_agent("fixture", name)
    head = store.start_execution("fixture", agent, older.execution_id)
    store.put_agent("fixture", replace(head, state="ended"))
    registry = store.execution_registry

    assert registry.archive("fixture") == 1

    assert set(section(store, "executions")) == {head.execution_id}
    assert set(section(store, "archive")) == {older.execution_id}
    assert registry.occupants("fixture") == {"eng-9@fixture": store.execution("fixture", head.execution_id)}


@pytest.mark.feature("swarm-archive-prunes-intents")
def test_archive_prunes_intents_for_the_rows_it_archives(store):
    from scripts.swarm import lease

    held = lease.acquire(store, "fixture", "home")
    assert held is not None
    with lease.fencing(held.epoch):
        first, second, third, other = history(store)
        assert first.execution_id in section(store, "intents")
        assert second.execution_id in section(store, "intents")

    assert store.execution_registry.archive("fixture") == 3

    intents = section(store, "intents")
    assert first.execution_id not in intents
    assert second.execution_id not in intents
    assert third.execution_id in intents
    assert other.execution_id not in intents


@pytest.mark.feature("swarm-archive-prunes-stale-intents")
@pytest.mark.parametrize("external", [False, True])
def test_archive_prunes_intents_left_by_executions_archived_before_the_prune(store: RedisStore, external: bool) -> None:
    from scripts.swarm import lease

    held = lease.acquire(store, "fixture", "home")
    assert held is not None
    with lease.fencing(held.epoch):
        first, second, third, other = history(store)
    if external:
        externalize(store, "fixture")
    assert store.execution_registry.archive("fixture") == 3
    backlog = {
        row.execution_id: {
            "execution_id": row.execution_id,
            "generation": row.generation,
            "controller_epoch": held.epoch,
        }
        for row in (first, second, other)
    }
    fencing.write(store, "fixture", lambda doc: doc["intents"].update(backlog))
    assert set(backlog) <= set(section(store, "intents"))

    assert store.execution_registry.archive("fixture") == 0

    assert set(section(store, "intents")) == {third.execution_id}


@pytest.mark.feature("swarm-archive-prunes-stale-intents")
@pytest.mark.parametrize("body", [{}, {"execution_id": "exe-elsewhere"}])
def test_archive_keeps_an_intents_entry_that_is_not_an_execution_admission(
    store: RedisStore, body: dict[str, str]
) -> None:
    from scripts.swarm import lease

    held = lease.acquire(store, "fixture", "home")
    assert held is not None
    with lease.fencing(held.epoch):
        live = started(store, "eng-1@fixture")
    entry = {**body, "epoch": held.epoch}

    fencing.write(store, "fixture", lambda doc: doc["intents"].update(i=entry))
    assert "i" in section(store, "intents")

    assert store.execution_registry.archive("fixture") == 0

    intents = section(store, "intents")
    assert intents["i"] == entry
    assert live.execution_id in intents


@pytest.mark.parametrize("external", [False, True])
def test_fenced_archive_and_rows_written_in_the_old_layout_reach_old_readers(store: RedisStore, external: bool) -> None:
    from scripts.swarm import lease

    first, second, third, other = history(store)
    if external:
        externalize(store, "fixture")
    held = lease.acquire(store, "fixture", "home")
    assert held is not None
    with lease.fencing(held.epoch):
        assert store.execution_registry.archive("fixture") == 3
        store.put_agent("fixture", replace(third, state="working"))
    port = fencing.records(store, "fixture")
    assert port.layout("fixture") == fencing.DOCUMENT
    doc = fencing.read(store, "fixture")
    executions = fencing.read_executions(store, "fixture")
    assert set(doc["archive"]) == {first.execution_id, second.execution_id, other.execution_id}
    assert executions == doc["executions"]
    assert executions[third.execution_id]["state"] == "working"
    for execution_id, row in doc["archive"].items():
        found = port.record("fixture", "archive", execution_id)
        assert found is not None
        assert found.value == row
    for execution_id, row in executions.items():
        found = port.record("fixture", "executions", execution_id)
        assert found is not None
        assert found.value == row


def test_managed_reads_the_archive_inside_redis(store, monkeypatch):
    first, second, third, other = history(store)
    registry = store.execution_registry
    registry.archive("fixture")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    archive = store.key("fixture", "executions-archive")
    hvals = store.redis.hvals

    def refusing(key):
        assert key != archive, "the archive was read into the client"
        return hvals(key)

    monkeypatch.setattr(store.redis, "hvals", refusing)
    assert registry.managed("fixture", first.name) is True
    assert registry.managed("fixture", third.name) is True
    assert registry.managed("fixture", first.name[:-1]) is False
    assert registry.managed("fixture", "nobody@fixture") is False


def test_a_hive_member_reads_the_archive_it_may_only_read(store, monkeypatch):
    first, second, third, other = history(store)
    registry = store.execution_registry
    registry.archive("fixture")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", "https://hive.example:8770")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "m1")
    archive = store.key("fixture", "executions-archive")

    def refusing(name: str, *args: object) -> None:
        assert name != "EVAL" or args[2] != archive, "the archive key was declared to a script"

    monkeypatch.setattr(store.redis.server, "on_command", refusing)
    assert registry.managed("fixture", first.name) is True
    assert registry.managed("fixture", third.name) is True
    assert registry.managed("fixture", "nobody@fixture") is False


def timed_steps(capsys, write):
    from scripts.swarm import timing

    capsys.readouterr()
    with timing.tick("fixture"):
        write()
    rows = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    return {row["step"] for row in rows if row.get("event") == "swarm_tick_step" and row["phase"] == "finished"}


def test_a_legacy_agent_write_times_its_managed_check_and_commit(store, capsys):
    from scripts.swarm import timing

    legacy = AgentRecord("engineer@fixture-0009", "eng", "task", seat="eng-9@fixture")
    steps = timed_steps(capsys, lambda: store.put_agent("fixture", legacy))
    with store.redis.pipeline() as pipe:
        execute = timing.named(pipe.execute)
    parts = [timing.named(ExecutionRegistry._put), execute]
    assert [part for part in parts if part not in steps] == []


def test_an_identified_agent_write_times_its_update_reads_and_commit(store, capsys):
    from scripts.swarm import timing

    live = started(store, "eng-1@fixture")
    steps = timed_steps(capsys, lambda: store.put_agent("fixture", replace(live, pane_id="pane-7")))
    with store.redis.pipeline() as pipe:
        execute = timing.named(pipe.execute)
    parts = [
        timing.named(ExecutionRegistry._put),
        timing.named(ExecutionRegistry._update),
        execute,
    ]
    assert [part for part in parts if part not in steps] == []
    assert next(a for a in store.agents("fixture") if a.name == live.name).pane_id == "pane-7"


def test_set_pane_still_finds_an_archived_attempt(store):
    first, *_ = history(store)
    store.execution_registry.archive("fixture")

    store.execution_registry.set_pane("fixture", first.execution_id, "pane-9")

    assert store.execution("fixture", first.execution_id).pane_id == "pane-9"
    assert first.execution_id not in section(store, "archive")


@pytest.mark.parametrize("archived", [False, True])
def test_set_pane_on_a_replaced_run_keeps_its_dropped_agent_out_of_the_live_list(store, archived):
    first, second, third, other = history(store)
    if archived:
        store.execution_registry.archive("fixture")
    live = store.redis.hgetall(store.key("fixture", "agents"))

    store.execution_registry.set_pane("fixture", first.execution_id, "pane-9")

    assert store.execution("fixture", first.execution_id).pane_id == "pane-9"
    assert store.redis.hgetall(store.key("fixture", "agents")) == live
    assert [agent.name for agent in store.agents("fixture")] == [third.name]


def test_set_pane_never_shows_an_agent_dropped_during_the_write(store, monkeypatch):
    current = started(store, "eng-1@fixture")
    project = store.project_agent

    def dropped_first(slug, *args, **kwargs):
        store.redis.hdel(store.key(slug, "agents"), current.name)
        return project(slug, *args, **kwargs)

    monkeypatch.setattr(store, "project_agent", dropped_first)

    store.execution_registry.set_pane("fixture", current.execution_id, "pane-9")

    assert store.execution("fixture", current.execution_id).pane_id == "pane-9"
    assert not store.redis.hexists(store.key("fixture", "agents"), current.name)


def test_set_pane_retries_when_its_run_record_changes_during_the_write(store, monkeypatch):
    current = started(store, "eng-1@fixture")
    states = state.for_store(store, fencing.BUCKET)
    raced = []

    class Racing:
        def get(self, key):
            return states.get(key)

        def create(self, key, value):
            return states.create(key, value)

        def update(self, key, value, revision):
            if not raced:
                raced.append(True)
                entry = states.get(key)
                doc = json.loads(entry.value)
                row = doc["executions"][current.execution_id]
                doc["executions"][current.execution_id] = {**row, "pane_id": "pane-race"}
                states.update(key, json.dumps(doc).encode(), entry.revision)
            return states.update(key, value, revision)

    monkeypatch.setattr(fencing.state, "for_store", lambda *args, **kwargs: Racing())

    store.execution_registry.set_pane("fixture", current.execution_id, "pane-9")

    assert raced == [True]
    assert store.execution("fixture", current.execution_id).pane_id == "pane-9"


def test_set_pane_on_an_earlier_run_of_a_live_name_keeps_the_latest_projection(store):
    agent = AgentRecord(store.next_name("fixture", "eng"), "eng", "task", seat="eng-3@fixture")
    one = store.start_execution("fixture", agent)
    store.start_execution("fixture", replace(agent, state="working"), one.execution_id)
    live = store.redis.hgetall(store.key("fixture", "agents"))

    store.execution_registry.set_pane("fixture", one.execution_id, "pane-9")

    assert store.execution("fixture", one.execution_id).pane_id == "pane-9"
    assert store.redis.hgetall(store.key("fixture", "agents")) == live


DECISION = {"harness": "codex", "profile": "engineer", "account": "work", "model": "gpt-5", "effort": "high"}


@pytest.mark.feature("events-launch-decision-record")
def test_set_launch_writes_the_decision_onto_the_live_head_and_its_projection(store):
    current = started(store, "eng-1@fixture")

    assert store.execution_registry.set_launch("fixture", current.execution_id, DECISION) is True

    record = store.execution("fixture", current.execution_id)
    [agent] = store.agents("fixture")
    assert {field: getattr(record, field) for field in DECISION} == DECISION
    assert (record.name, record.seat, record.state) == (current.name, current.seat, current.state)
    assert {field: getattr(agent, field) for field in DECISION} == DECISION
    assert (agent.name, agent.seat, agent.execution_id) == (current.name, "eng-1@fixture", current.execution_id)


@pytest.mark.feature("events-launch-decision-record")
def test_set_launch_never_shows_an_agent_dropped_during_the_write(store, monkeypatch):
    from scripts.swarm import execution

    current = started(store, "eng-1@fixture")
    project = store.project_agent
    writes = execution._writes
    locked = []

    def lock(slug):
        locked.append(slug)
        return writes(slug)

    def dropped_first(slug, *args, **kwargs):
        store.redis.hdel(store.key(slug, "agents"), current.name)
        return project(slug, *args, **kwargs)

    monkeypatch.setattr(execution, "_writes", lock)
    monkeypatch.setattr(store, "project_agent", dropped_first)

    assert store.execution_registry.set_launch("fixture", current.execution_id, DECISION) is True

    assert locked == ["fixture"]
    assert store.execution("fixture", current.execution_id).harness == "codex"
    assert not store.redis.hexists(store.key("fixture", "agents"), current.name)


@pytest.mark.feature("events-started-working")
def test_set_launch_from_a_state_writes_only_while_the_run_is_still_in_it(store):
    working = started(store, "eng-1@fixture")
    agent = AgentRecord(store.next_name("fixture", "eng"), "eng", "task", seat="eng-2@fixture", state="starting")
    starting = store.start_execution("fixture", agent)
    write = {"state": "working", "pane_id": "w1:p3", "launched_at": 6_500}

    assert store.execution_registry.set_launch("fixture", working.execution_id, write, only_from="starting") is False
    assert store.execution_registry.set_launch("fixture", starting.execution_id, write, only_from="starting") is True

    assert store.execution("fixture", working.execution_id).pane_id == ""
    written = store.execution("fixture", starting.execution_id)
    assert (written.state, written.pane_id, written.launched_at) == ("working", "w1:p3", 6_500)


@pytest.mark.feature("events-launch-decision-record")
@pytest.mark.parametrize("which", ["replaced", "dropped", "unknown", "earlier", "unlisted"])
def test_set_launch_changes_nothing_for_a_run_that_is_not_a_listed_seat_head(store, which):
    first, _, _, other = history(store)
    agent = AgentRecord(store.next_name("fixture", "eng"), "eng", "task", seat="eng-3@fixture")
    earlier = store.start_execution("fixture", agent)
    store.start_execution("fixture", replace(agent, state="working"), earlier.execution_id)
    unlisted = started(store, "eng-4@fixture")
    store.redis.hdel(store.key("fixture", "agents"), unlisted.name)
    execution_id = {
        "replaced": first.execution_id,
        "dropped": other.execution_id,
        "unknown": "missing",
        "earlier": earlier.execution_id,
        "unlisted": unlisted.execution_id,
    }[which]
    executions = section(store, "executions")
    live = store.redis.hgetall(store.key("fixture", "agents"))

    assert store.execution_registry.set_launch("fixture", execution_id, DECISION) is False

    assert section(store, "executions") == executions
    assert store.redis.hgetall(store.key("fixture", "agents")) == live


PLACED = {"overlays": ["brain"], "profile_decision": {"profile": "engineer", "validation": {"home": "/homes/codex"}}}


@pytest.mark.feature("execution-launch-decision-survives-stale-put")
def test_a_put_from_a_copy_read_after_the_launch_decision_still_lands_a_blanked_field(store):
    current = started(store, "eng-1@fixture")
    store.execution_registry.set_launch("fixture", current.execution_id, {**DECISION, **PLACED})
    [fresh] = store.agents("fixture")

    store.put_agent("fixture", replace(fresh, account=""))

    record = store.execution("fixture", current.execution_id)
    assert record.account == ""
    assert (record.harness, record.profile, record.profile_decision) == (
        "codex",
        "engineer",
        PLACED["profile_decision"],
    )


@pytest.mark.feature("execution-launch-decision-survives-stale-put")
def test_a_put_from_a_copy_read_before_the_launch_decision_keeps_the_decision(store):
    from scripts.swarm import live_binding

    current = started(store, "eng-1@fixture")
    [stale] = store.agents("fixture")
    store.execution_registry.set_launch("fixture", current.execution_id, {**DECISION, **PLACED})

    store.put_agent("fixture", replace(stale, model="gpt-5.1", model_source="session"))

    record = store.execution("fixture", current.execution_id)
    [agent] = store.agents("fixture")
    kept = {**DECISION, **PLACED, "model": "gpt-5.1"}
    assert {field: getattr(record, field) for field in kept} == kept
    assert {field: getattr(agent, field) for field in kept} == kept
    assert record.model_source == "session"
    observed = {"harness": "codex", "profile": "engineer", "account": "work"}
    assert not {"profile", "account"} & set(live_binding.unknown(agent, observed))


@pytest.mark.feature("execution-launch-decision-survives-stale-put")
def test_a_registry_update_that_clears_the_profile_decision_still_clears_it(store):
    current = started(store, "eng-1@fixture")
    store.execution_registry.set_launch("fixture", current.execution_id, {**DECISION, **PLACED})
    held = store.execution("fixture", current.execution_id)

    store.execution_registry.update("fixture", replace(held, profile_decision={}))

    record = store.execution("fixture", current.execution_id)
    assert record.profile_decision == {}
    assert (record.harness, record.profile, record.account) == ("codex", "engineer", "work")


ADOPTED = {"harness": "codex", "transport": "app_server", "profile": "engineer", "account": "work"}


@pytest.mark.feature("codex-adopt-keeps-launch-record")
def test_a_put_from_a_copy_read_while_the_codex_adopt_step_lands_keeps_the_launch_record(store: RedisStore) -> None:
    current = started(store, "eng-1@fixture")
    listed = store.key("fixture", "agents")
    before = store.redis.hget(listed, current.name)
    store.execution_registry.set_launch("fixture", current.execution_id, ADOPTED)
    store.redis.hset(listed, current.name, before)
    [stale] = store.agents("fixture")
    assert (stale.transport, stale.harness, stale.profile, stale.account) == ("app_server", "", "", "")

    store.put_agent("fixture", replace(stale, model="gpt-5.1"))

    record = store.execution("fixture", current.execution_id)
    assert record.profile_decision == {}
    assert {field: getattr(record, field) for field in ADOPTED} == ADOPTED
    assert record.model == "gpt-5.1"


@pytest.mark.feature("codex-adopt-keeps-launch-record")
def test_a_put_from_a_copy_read_after_the_codex_adopt_step_still_lands_a_blanked_account(store: RedisStore) -> None:
    current = started(store, "eng-1@fixture")
    store.execution_registry.set_launch("fixture", current.execution_id, ADOPTED)
    [fresh] = store.agents("fixture")

    store.put_agent("fixture", replace(fresh, account=""))

    record = store.execution("fixture", current.execution_id)
    assert (record.harness, record.profile, record.account) == ("codex", "engineer", "")


LAUNCHED = {"state": "working", "pane_id": "w1:p3", "launched_at": 6_500}


def launched_after_copy(store: RedisStore, layout: str) -> AgentRecord:
    """A copy of a starting agent, read before the launch its execution now records."""
    if layout == "records":
        fencing.migrate_records(store, "fixture", writers_upgraded=True)
    name = store.next_name("fixture", "eng")
    store.start_execution("fixture", AgentRecord(name, "eng", "task", seat="eng-1@fixture", state="starting"))
    [copy] = store.agents("fixture")
    assert store.execution_registry.set_launch("fixture", copy.execution_id, LAUNCHED, only_from="starting")
    return copy


@pytest.mark.feature("agent-record-launch-survives-old-copy")
@pytest.mark.parametrize("layout", ["document", "records"])
@pytest.mark.parametrize("state", ["finished", "awaiting-decision", "suspect"])
def test_a_put_from_a_copy_read_before_the_launch_still_lands_the_state_it_changes(
    store: RedisStore, layout: str, state: str
) -> None:
    copy = launched_after_copy(store, layout)

    store.put_agent("fixture", replace(copy, state=state))

    [agent] = store.agents("fixture")
    assert (agent.state, store.execution("fixture", copy.execution_id).state) == (state, state)


@pytest.mark.feature("agent-record-launch-survives-old-copy")
@pytest.mark.parametrize("layout", ["document", "records"])
def test_a_put_puts_a_listed_row_that_fell_behind_the_launch_right(store: RedisStore, layout: str) -> None:
    copy = launched_after_copy(store, layout)
    listed = store.key("fixture", "agents")
    row = json.loads(store.redis.hget(listed, copy.name))
    store.redis.hset(listed, copy.name, json.dumps({**row, "state": "starting", "pane_id": "", "launched_at": 0}))
    [behind] = store.agents("fixture")
    assert (behind.state, behind.pane_id, behind.launched_at) == ("starting", "", 0)

    store.put_agent("fixture", behind)

    [agent] = store.agents("fixture")
    assert {field: getattr(agent, field) for field in LAUNCHED} == LAUNCHED


@pytest.mark.feature("agent-record-launch-survives-old-copy")
@pytest.mark.parametrize("layout", ["document", "records"])
def test_a_put_from_a_copy_read_before_the_launch_never_lists_an_unlisted_agent(store: RedisStore, layout: str) -> None:
    copy = launched_after_copy(store, layout)
    store.redis.hdel(store.key("fixture", "agents"), copy.name)

    store.put_agent("fixture", copy)

    assert store.agents("fixture") == []


RESUMED = {"state": "working", "pane_id": "w2:p5", "launched_at": 9_000, "account": "second", "model": "opus"}


def held_by_both(store: RedisStore, fields: dict[str, Any]) -> None:
    """The list row and the execution of the one agent both hold these fields."""
    [agent] = store.agents("fixture")
    record = store.execution("fixture", agent.execution_id)
    for held in (agent, record):
        assert {field: getattr(held, field) for field in fields} == fields


@pytest.mark.feature("agent-record-older-copy-never-wins")
@pytest.mark.parametrize("layout", ["document", "records"])
@pytest.mark.parametrize(("state", "kept"), [("working", "working"), ("suspect", "working"), ("finished", "finished")])
def test_a_put_from_a_copy_read_before_a_resume_keeps_the_resumed_launch(
    store: RedisStore, layout: str, state: str, kept: str
) -> None:
    launched_after_copy(store, layout)
    [copy] = store.agents("fixture")
    store.put_agent("fixture", replace(copy, **RESUMED))
    held_by_both(store, RESUMED)

    store.put_agent("fixture", replace(copy, state=state, idle_ticks=2))

    held_by_both(store, {**RESUMED, "state": kept, "idle_ticks": 2})


@pytest.mark.feature("agent-record-older-copy-never-wins")
def test_the_fields_kept_from_a_later_launch_are_all_a_launch_reports() -> None:
    from scripts.swarm.execution import IMMUTABLE, RELAUNCH_RECORD
    from scripts.swarm.tick import Placed

    reported = {field.name for field in fields(Placed)} & {field.name for field in fields(AgentRecord)}

    assert set(RELAUNCH_RECORD) == {*reported, "member"} - set(IMMUTABLE)


@pytest.mark.feature("agent-record-older-copy-never-wins")
@pytest.mark.parametrize("layout", ["document", "records"])
def test_a_put_from_a_copy_read_before_a_pod_was_recorded_keeps_the_pod_of_the_launch(
    store: RedisStore, layout: str
) -> None:
    unlaunched = launched_after_copy(store, layout)
    [copy] = store.agents("fixture")
    store.put_agent("fixture", replace(copy, **RESUMED, member="pod-1"))

    for older in (copy, unlaunched):
        store.put_agent("fixture", replace(older, idle_ticks=2))

        held_by_both(store, {"member": "pod-1", "pane_id": RESUMED["pane_id"]})


@pytest.mark.feature("agent-record-older-copy-never-wins")
@pytest.mark.parametrize("layout", ["document", "records"])
def test_a_put_from_a_copy_of_the_admitted_pod_keeps_the_sibling_pod_that_launched(
    store: RedisStore, layout: str
) -> None:
    admitted = replace(launched_after_copy(store, layout), member="pod-1")
    [copy] = store.agents("fixture")
    store.put_agent("fixture", replace(copy, **RESUMED, member="pod-2"))

    store.put_agent("fixture", replace(admitted, idle_ticks=2))

    held_by_both(store, {"member": "pod-2", "pane_id": RESUMED["pane_id"], "idle_ticks": 2})


@pytest.mark.feature("agent-record-older-copy-never-wins")
@pytest.mark.parametrize("layout", ["document", "records"])
def test_a_put_from_a_copy_read_before_a_pane_move_keeps_the_moved_pane(store: RedisStore, layout: str) -> None:
    launched_after_copy(store, layout)
    [copy] = store.agents("fixture")
    store.execution_registry.set_pane("fixture", copy.execution_id, "w2:p5")

    store.put_agent("fixture", replace(copy, idle_ticks=2))

    held_by_both(store, {"pane_id": "w2:p5", "idle_ticks": 2, "state": "working"})


@pytest.mark.feature("agent-record-older-copy-never-wins")
@pytest.mark.parametrize("layout", ["document", "records"])
def test_a_put_from_a_copy_with_a_pane_but_no_launch_keeps_the_pane_of_the_launch(
    store: RedisStore, layout: str
) -> None:
    copy = replace(launched_after_copy(store, layout), pane_id="w0:p1", conversation_id="thread-a")

    store.put_agent("fixture", copy)

    held_by_both(store, {**LAUNCHED, "conversation_id": "thread-a"})


@pytest.mark.feature("agent-record-older-copy-never-wins")
def test_a_put_of_an_agent_with_no_execution_from_a_copy_read_before_a_resume_keeps_the_launch(
    store: RedisStore,
) -> None:
    copy = AgentRecord("fixture-eng-1", "eng", "task", **LAUNCHED)
    store.put_agent("fixture", copy)
    store.put_agent("fixture", replace(copy, **RESUMED))

    store.put_agent("fixture", replace(copy, idle_ticks=2))

    [agent] = store.agents("fixture")
    assert {field: getattr(agent, field) for field in RESUMED} == RESUMED
    assert agent.idle_ticks == 2


def overtaken(store: RedisStore, monkeypatch: pytest.MonkeyPatch, later: Callable[[RedisStore], object]) -> None:
    """Runs a write of a second server between the commit of the next write of this one and its list row."""
    from tests.store_double import StoreDouble

    project = store.project_agent
    second = RedisStore(StoreDouble(server=store.redis.server))

    def after_the_second(slug: str, *args: Any, **kwargs: Any) -> None:
        monkeypatch.setattr(store, "project_agent", project)
        later(second)
        project(slug, *args, **kwargs)

    monkeypatch.setattr(store, "project_agent", after_the_second)


@pytest.mark.feature("agent-record-older-copy-never-wins")
@pytest.mark.parametrize("layout", ["document", "records"])
@pytest.mark.parametrize("write", ["put", "pane", "launch"])
def test_a_list_row_overtaken_by_a_second_server_holds_the_newer_record(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, layout: str, write: str
) -> None:
    launched_after_copy(store, layout)
    [copy] = store.agents("fixture")
    overtaken(store, monkeypatch, lambda second: second.put_agent("fixture", replace(copy, **RESUMED)))

    if write == "put":
        store.put_agent("fixture", replace(copy, idle_ticks=2))
    elif write == "pane":
        store.execution_registry.set_pane("fixture", copy.execution_id, "w1:p4")
    else:
        store.execution_registry.set_launch("fixture", copy.execution_id, {"model": "sonnet"})

    held_by_both(store, RESUMED)


@pytest.mark.feature("agent-record-older-copy-never-wins")
@pytest.mark.parametrize("layout", ["document", "records"])
def test_a_list_row_overtaken_by_a_drop_never_lists_the_agent_again(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    launched_after_copy(store, layout)
    [copy] = store.agents("fixture")
    overtaken(store, monkeypatch, lambda second: second.drop_agent("fixture", copy.name))

    store.put_agent("fixture", replace(copy, idle_ticks=2))

    assert store.agents("fixture") == []


def test_archive_keeps_every_row_of_a_live_name_and_seat_head_ties(store):
    agent = AgentRecord(store.next_name("fixture", "eng"), "eng", "task", seat="eng-3@fixture")
    one = store.start_execution("fixture", agent)
    two = store.start_execution("fixture", agent, one.execution_id)
    three = store.start_execution("fixture", agent, two.execution_id)
    tie = {**section(store, "executions")[three.execution_id], "name": "gone@fixture", "execution_id": "exe-tie"}
    fencing.write(store, "fixture", lambda doc: doc["executions"].update({"exe-tie": tie}))
    registry = store.execution_registry
    agents, occupants = registry.agents("fixture"), registry.occupants("fixture")
    assert [a.name for a in agents] == [agent.name]

    assert registry.archive("fixture") == 0

    assert set(section(store, "executions")) == {one.execution_id, two.execution_id, three.execution_id, "exe-tie"}
    assert registry.agents("fixture") == agents
    assert registry.occupants("fixture") == occupants


def test_archive_keeps_rows_without_a_seat_or_generation(store):
    history(store)
    rows = {"legacy": {"name": "old@fixture"}, "nameless": {"seat": "eng-1@fixture", "generation": 0}}
    fencing.write(store, "fixture", lambda doc: doc["executions"].update(rows))

    store.execution_registry.archive("fixture")

    assert {"legacy", "nameless"} <= set(section(store, "executions"))


@pytest.mark.feature("swarm-archive-prunes-intents")
def test_reconcile_archives_dead_rows(store):
    from scripts.swarm import lease

    held = lease.acquire(store, "fixture", "home")
    assert held is not None
    with lease.fencing(held.epoch):
        first, second, third, other = history(store)
    runtime = MagicMock()
    runtime.live_names.return_value = set()

    ExecutionRegistry(store).reconcile("fixture", runtime, 0)

    assert set(section(store, "archive")) == {first.execution_id, second.execution_id, other.execution_id}
    assert first.execution_id not in section(store, "intents")
    assert second.execution_id not in section(store, "intents")


def test_a_first_read_imports_the_legacy_execution_hashes(store):
    agent = AgentRecord("old@fixture", "eng", "task", seat="eng-1@fixture", execution_id="exe-old", generation=1)
    store.redis.hset(store.key("other", "executions"), "exe-old", json.dumps(asdict(agent)))
    store.redis.hset(store.key("other", "executions-archive"), "exe-older", json.dumps(asdict(agent)))
    doc = fencing.read(store, "other")
    assert set(doc["executions"]) == {"exe-old"}
    assert set(doc["archive"]) == {"exe-older"}


VALIDATION = {"state": "validated", "pid": 7, "revisions": {"/repo": "abc"}, "source_blobs": [{"path": "CLAUDE.md"}]}


def validated(store, seat, previous=""):
    agent = AgentRecord(
        store.next_name("fixture", "eng"), "eng", "task", seat=seat, profile_decision={"validation": dict(VALIDATION)}
    )
    return store.start_execution("fixture", agent, previous)


def test_archive_drops_binding_source_blobs_and_keeps_the_rest_of_the_validation(store):
    first = validated(store, "eng-1@fixture")
    store.drop_agent("fixture", first.name)
    second = validated(store, "eng-1@fixture", first.execution_id)

    assert store.execution_registry.archive("fixture") == 1

    archived = section(store, "archive")[first.execution_id]["profile_decision"]["validation"]
    live = section(store, "executions")[second.execution_id]["profile_decision"]["validation"]
    assert archived == {key: value for key, value in VALIDATION.items() if key != "source_blobs"}
    assert live == VALIDATION
    assert store.execution("fixture", first.execution_id).profile_decision["validation"]["state"] == "validated"


@pytest.mark.feature("agent-history-without-source-blobs")
def test_the_history_row_drops_binding_source_blobs_and_still_counts_as_a_launch(store: RedisStore) -> None:
    first = validated(store, "eng-1@fixture")
    store.drop_agent("fixture", first.name)

    [row] = [json.loads(raw) for raw in store.redis.lrange(store.key("fixture", "history"), 0, -1)]
    assert row["profile_decision"] == {
        "validation": {key: value for key, value in VALIDATION.items() if key != "source_blobs"}
    }
    assert [launch["agent"] for launch in store.launches("fixture")] == [first.name]


def test_archive_compacts_rows_archived_before_it_dropped_source_blobs(store):
    first = validated(store, "eng-1@fixture")
    store.drop_agent("fixture", first.name)
    validated(store, "eng-1@fixture", first.execution_id)
    bare = {"name": "old@fixture", "seat": "eng-9@fixture", "generation": 1, "execution_id": "exe-bare"}

    def legacy(doc):
        doc["archive"][first.execution_id] = doc["executions"].pop(first.execution_id)
        doc["archive"]["exe-bare"] = dict(bare)

    fencing.write(store, "fixture", legacy)
    assert "source_blobs" in section(store, "archive")[first.execution_id]["profile_decision"]["validation"]

    assert store.execution_registry.archive("fixture") == 0
    assert "source_blobs" not in section(store, "archive")[first.execution_id]["profile_decision"]["validation"]
    assert section(store, "archive")["exe-bare"] == bare
    compacted = fencing._states(store).get("fixture").revision
    assert store.execution_registry.archive("fixture") == 0
    assert fencing._states(store).get("fixture").revision == compacted


def test_the_tick_reconcile_archives_without_source_blobs(store):
    first = validated(store, "eng-1@fixture")
    store.drop_agent("fixture", first.name)
    validated(store, "eng-1@fixture", first.execution_id)
    runtime = MagicMock()
    runtime.live_names.return_value = set()

    ExecutionRegistry(store).reconcile("fixture", runtime, 0)

    assert "source_blobs" not in section(store, "archive")[first.execution_id]["profile_decision"]["validation"]
