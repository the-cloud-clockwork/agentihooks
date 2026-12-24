import json
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.swarm import execution, fencing
from scripts.swarm.execution import ExecutionRegistry
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, SwarmError

pytestmark = pytest.mark.unit


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("fixture", "agentihooks", 1, 0))
    assert isinstance(store.execution_registry, ExecutionRegistry)
    return store


@pytest.fixture
def agent(store):
    return AgentRecord(store.next_name("fixture", "eng"), "eng", "task", seat="eng-1@fixture", started_at=123)


def target(uid=""):
    fixture = json.loads((Path(__file__).parents[1] / "fixtures/swarm_v2/execution-identity.json").read_text())
    return {**fixture["attempts"][0]["runtime_target"], "pod_uid": uid}


@pytest.mark.parametrize("repeat", range(2))
def test_three_attempts_preserve_logical_identity(store, agent, repeat):
    first = store.start_execution("fixture", replace(agent, runtime_backend="kubernetes", runtime_target=target()))
    assert first.execution_id
    assert first.generation == 1
    assert store.execution("fixture", first.execution_id) == first
    first = replace(first, runtime_target=target("pod-one"))
    store.put_agent("fixture", first)
    store.memory.learn(agent.seat, agent.name, "Preserve seat evidence because replacements lose process memory", 123)
    memory = store.memory.learned(agent.seat)
    second = store.start_execution(
        "fixture", replace(agent, runtime_backend="kubernetes", runtime_target=target("pod-two")), first.execution_id
    )
    third = store.start_execution("fixture", agent, second.execution_id)
    assert len({first.execution_id, second.execution_id, third.execution_id}) == 3
    assert [a.generation for a in store.executions("fixture", agent.seat)] == [1, 2, 3]
    assert [a.name for a in store.executions("fixture", agent.seat)] == [agent.name] * 3
    assert [a.task for a in store.executions("fixture", agent.seat)] == [agent.task] * 3
    assert store.agents("fixture") == [third]
    assert store.memory.learned(agent.seat) == memory
    assert store.execution_identity_conflicts_total("fixture") == 0


def test_agent_reads_transfer_only_the_latest_visible_attempt(store, agent):
    first = store.start_execution("fixture", agent)
    second = store.start_execution("fixture", agent, first.execution_id)
    third = store.start_execution("fixture", agent, second.execution_id)
    assert store.agents("fixture") == [third]


def test_agent_reads_decode_only_attempts_of_current_agents(store, agent):
    current = store.start_execution("fixture", agent)
    reordered = {**asdict(current), "generation": 2, "execution_id": "exe-later"}

    def seed(doc):
        doc["executions"]["exe-later"] = reordered

    fencing.write(store, "fixture", seed)
    assert store.agents("fixture") == [replace(current, execution_id="exe-later", generation=2)]


@pytest.mark.parametrize("query", ["occupants", "managed"])
def test_identity_queries_do_not_download_past_attempts(store, agent, query):
    first = store.start_execution("fixture", agent)
    second = store.start_execution("fixture", agent, first.execution_id)
    third = store.start_execution("fixture", agent, second.execution_id)
    if query == "occupants":
        assert store.execution_registry.occupants("fixture") == {agent.seat: third}
    else:
        assert store.execution_registry.managed("fixture", agent.name) is True
        assert store.execution_registry.managed("fixture", "missing") is False


def protected(store, slug="fixture"):
    dumped = {
        key: store.redis.dump(key)
        for key in store.redis.scan_iter()
        if ":state:fencing:" not in key and ":state:counters:" not in key
    }
    dumped["fencing"] = fencing.read(store, slug)
    return dumped


@pytest.mark.parametrize(
    "fault", ["uid", "label", "stale", "generation", "runtime_backend", "task", "seat", "empty", "name"]
)
def test_conflicts_refuse_without_changing_identity(store, agent, fault):
    first = store.start_execution(
        "fixture", replace(agent, runtime_backend="kubernetes", runtime_target=target("pod-one"))
    )
    second = store.start_execution(
        "fixture", replace(agent, runtime_backend="kubernetes", runtime_target=target("pod-two")), first.execution_id
    )
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        if fault == "uid":
            store.start_execution(
                "fixture",
                replace(agent, runtime_backend="kubernetes", runtime_target=target("pod-one")),
                second.execution_id,
            )
        elif fault == "label":
            store.execution("fixture", "shared-label")
        elif fault == "stale":
            store.put_agent("fixture", first)
        elif fault == "empty":
            store.put_agent("fixture", agent)
        elif fault == "name":
            store.start_execution("fixture", replace(agent, name="shared-label"), second.execution_id)
        else:
            value = {"generation": 99, "runtime_backend": "local", "task": "other", "seat": "eng-2@fixture"}[fault]
            store.put_agent("fixture", replace(second, **{fault: value}))
    assert protected(store) == before
    assert store.execution_identity_conflicts_total("fixture") == 1
    assert store.agents("fixture") == [second]
    messages = {
        "uid": "Pod UID already belongs to another execution",
        "label": "unknown execution identity; display labels cannot identify attempts",
        "name": "execution requires a registered canonical agent name",
        "runtime_backend": "unsupported runtime target identity field",
    }
    assert str(error.value) == messages.get(fault, "stale or changed execution identity")


@pytest.mark.feature("swarm-tick-step-conflict-detail")
def test_a_step_refused_by_an_identity_conflict_records_the_conflict_message(
    store: RedisStore, agent: AgentRecord, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import timing

    first = store.start_execution("fixture", agent)
    store.start_execution("fixture", replace(agent, started_at=456), first.execution_id)
    with pytest.raises(SwarmError), timing.tick("fixture"), timing.step("session models"):
        store.put_agent("fixture", replace(first, model="claude-opus-5-5"))
    rows = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    finished = [row for row in rows if row.get("step") == "session models" and row["phase"] == "finished"]
    assert [(row["outcome"], row["detail"]) for row in finished] == [("error", "stale or changed execution identity")]


@pytest.mark.parametrize("repeat", range(2))
def test_restart_replay_snapshot_and_rollback(store, agent, repeat):
    first = store.start_execution("fixture", agent)
    second = store.start_execution("fixture", agent, first.execution_id)
    third = store.start_execution("fixture", agent, second.execution_id)
    restarted = RedisStore(store.redis)
    restarted.redis.delete(restarted.key("fixture", "agents"))
    assert restarted.execution_occupants("fixture") == {agent.seat: third}
    restarted.put_agent("fixture", third)
    restarted.put_agent("fixture", third)
    assert restarted.executions("fixture", agent.seat) == [first, second, third]
    state = restarted.export("fixture")
    from tests.store_double import StoreDouble

    restored = RedisStore(StoreDouble())
    restored.restore("fixture", state)
    assert restored.execution_occupants("fixture") == {agent.seat: third}
    assert restored.executions("fixture", agent.seat) == [first, second, third]
    preceding_fields = set(asdict(agent)) - {"execution_id", "generation", "runtime_backend", "runtime_target"}
    assert {k: v for k, v in asdict(third).items() if k in preceding_fields} == {
        k: v for k, v in asdict(agent).items() if k in preceding_fields
    }
    restored.drop_agent("fixture", third.name)
    assert restored.executions("fixture", agent.seat) == [first, second, replace(third, state="ended")]


def test_legacy_local_records_remain_readable(store, agent):
    row = asdict(agent)
    for key in ("execution_id", "generation", "runtime_backend", "runtime_target"):
        row.pop(key)
    store.redis.hset(store.key("fixture", "agents"), agent.name, json.dumps(row))
    assert store.agents("fixture") == [agent]
    store.put_agent("fixture", replace(agent, idle_ticks=2))
    assert store.agents("fixture")[0].idle_ticks == 2


def test_execution_metadata_schema(store, agent):
    from jsonschema import Draft202012Validator

    record = store.start_execution("fixture", agent)
    schema = json.loads((Path(__file__).parents[2] / "docs/swarm-v2/schemas/execution.json").read_text())
    Draft202012Validator(schema).validate(asdict(record))


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"runtime_backend": "unsupported"}, "unsupported runtime backend"),
        ({"seat": "eng-1@other"}, "execution seat does not belong to the swarm"),
        ({"seat": "label"}, "execution seat does not belong to the swarm"),
        ({"runtime_target": "label"}, "runtime target must be a structured identity"),
        ({"runtime_target": {"unexpected": "value"}}, "unsupported runtime target identity field"),
        ({"runtime_backend": "kubernetes", "runtime_target": {}}, "Kubernetes target requires namespace and Pod name"),
        (
            {"runtime_backend": "kubernetes", "runtime_target": {"pod_namespace": "", "pod_name": "pod"}},
            "Kubernetes target requires namespace and Pod name",
        ),
        (
            {"runtime_backend": "kubernetes", "runtime_target": {"pod_namespace": "workers", "pod_name": 1}},
            "Kubernetes target requires namespace and Pod name",
        ),
        ({"runtime_target": {"server_id": 1}}, "runtime target identity must be a string"),
        ({"runtime_target": {"pid": 0}}, "runtime PID must be a positive integer"),
        ({"runtime_target": {"pid": True}}, "runtime PID must be a positive integer"),
        ({"runtime_target": {"pid": 7, "pid_start": 0}}, "runtime PID start time must be a positive integer"),
        ({"runtime_target": {"pid": 7, "pid_start": "777"}}, "runtime PID start time must be a positive integer"),
        ({"runtime_target": {"pid": 7, "pid_start": True}}, "runtime PID start time must be a positive integer"),
        ({"execution_id": "exe-forged"}, "new execution identity and generation must be allocated by the store"),
        ({"generation": 9}, "new execution identity and generation must be allocated by the store"),
        ({"name": "engineer@ffffff-9999"}, "execution requires a registered canonical agent name"),
    ],
)
def test_invalid_admission_is_contained(store, agent, changes, message):
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        store.start_execution("fixture", replace(agent, **changes))
    assert str(error.value) == message
    assert protected(store) == before
    assert store.execution_identity_conflicts_total("fixture") == 1


def test_a_local_target_names_its_process_by_namespace_pid_and_start_time(store, agent):
    target = {"process_namespace": "boot/pid:[1]", "pid": 7, "pid_start": 1}
    assert store.start_execution("fixture", replace(agent, runtime_target=target)).runtime_target == target


@pytest.mark.parametrize("host", [None, 12])
def test_local_host_requires_a_string(store, agent, host):
    with pytest.raises(SwarmError, match="must be a string"):
        store.start_execution("fixture", replace(agent, runtime_target={"host_id": host}))


def test_local_host_binds_to_one_process_once(store, agent):
    initial = store.start_execution("fixture", replace(agent, runtime_target={"host_id": "host"}))
    target = {"host_id": "host", "process_namespace": "ns", "pid": 12, "pid_start": 34}
    store.put_agent("fixture", replace(initial, runtime_target=target))
    bound = store.execution("fixture", initial.execution_id)
    assert bound.runtime_target == target
    with pytest.raises(SwarmError, match="immutable"):
        store.put_agent("fixture", replace(bound, runtime_target={**target, "pid": 13}))


def test_kubernetes_target_cannot_use_a_local_host(store, agent):
    with pytest.raises(SwarmError, match="unsupported runtime target"):
        store.start_execution(
            "fixture",
            replace(
                agent,
                runtime_backend="kubernetes",
                runtime_target={"pod_namespace": "ns", "pod_name": "pod", "host_id": "host"},
            ),
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"runtime_target": target("changed")},
        {"runtime_target": target()},
        {"runtime_target": {**target("pod-one"), "pod_namespace": "other"}},
        {"runtime_target": {**target("pod-one"), "pod_name": "other"}},
        {"execution_id": "exe-forged"},
        {"name": "other"},
        {"lane": "ci"},
        {"started_at": 999},
    ],
)
def test_bound_attempt_cannot_change_its_identity(store, agent, changes):
    current = store.start_execution(
        "fixture", replace(agent, runtime_backend="kubernetes", runtime_target=target("pod-one"))
    )
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        store.put_agent("fixture", replace(current, **changes))
    assert str(error.value) == (
        "runtime target identity is immutable after binding"
        if "runtime_target" in changes
        else "stale or changed execution identity"
    )
    assert protected(store) == before
    assert store.execution("fixture", current.execution_id) == current


def test_new_attempt_requires_exact_predecessor(store, agent):
    current = store.start_execution("fixture", agent)
    for predecessor in ("", "label", "exe-forged"):
        before = protected(store)
        with pytest.raises(SwarmError) as error:
            store.start_execution("fixture", agent, predecessor)
        assert str(error.value) == "replacement does not match the current execution"
        assert protected(store) == before
    assert store.execution_occupants("fixture") == {agent.seat: current}


def test_alias_uses_the_naming_registry(store, agent):
    store.names.alias("old-alias", agent.name)
    current = store.start_execution("fixture", replace(agent, name="old-alias"))
    assert current.name == agent.name
    assert store.executions("fixture", agent.seat) == [current]


def test_replacement_name_keeps_seat_history_and_removes_old_projection(store, agent):
    first = store.start_execution("fixture", agent)
    next_name = store.next_name("fixture", "eng")
    second = store.start_execution("fixture", replace(agent, name=next_name), first.execution_id)
    assert store.agents("fixture") == [second]
    assert store.executions("fixture", agent.seat) == [first, second]
    assert store.execution_occupants("fixture") == {agent.seat: second}


def test_one_canonical_agent_cannot_occupy_two_execution_seats(store, agent):
    store.start_execution("fixture", agent)
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        store.start_execution("fixture", replace(agent, seat="eng-2@fixture"))
    assert str(error.value) == "canonical agent already belongs to another execution seat"
    assert protected(store) == before


def test_binding_cannot_steal_another_attempts_uid(store, agent):
    first = store.start_execution(
        "fixture", replace(agent, runtime_backend="kubernetes", runtime_target=target("pod-one"))
    )
    next_name = store.next_name("fixture", "eng")
    second = store.start_execution(
        "fixture",
        replace(agent, name=next_name, seat="eng-2@fixture", runtime_backend="kubernetes", runtime_target=target()),
    )
    before = protected(store)
    with pytest.raises(SwarmError, match="Pod UID"):
        store.put_agent("fixture", replace(second, runtime_target=target("pod-one")))
    assert protected(store) == before
    store.put_agent("fixture", replace(second, runtime_target=target("pod-two")))
    assert store.execution("fixture", first.execution_id) == first


def test_runtime_metadata_requires_execution_admission(store, agent):
    before = protected(store)
    with pytest.raises(SwarmError):
        store.put_agent("fixture", replace(agent, runtime_backend="kubernetes", runtime_target=target()))
    assert protected(store) == before


def test_uuid_collision_preserves_all_attempts(store, agent, monkeypatch):
    from types import SimpleNamespace

    from scripts.swarm import execution

    monkeypatch.setattr(execution, "uuid4", lambda: SimpleNamespace(hex="a" * 32))
    first = store.start_execution("fixture", agent)
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        store.start_execution("fixture", agent, first.execution_id)
    assert str(error.value) == "execution identity already exists"
    assert protected(store) == before


@pytest.mark.feature("registry-update-skips-ended-execution")
def test_a_write_onto_a_dropped_execution_leaves_it_ended_and_unlisted(store: RedisStore, agent: AgentRecord) -> None:
    current = store.start_execution("fixture", agent)
    store.drop_agent("fixture", agent.name, at=10)
    dropped = store.execution("fixture", current.execution_id)
    assert dropped.state == "ended"
    store.put_agent("fixture", replace(current, idle_ticks=1))
    assert store.execution("fixture", current.execution_id) == dropped
    assert store.agents("fixture") == []
    assert store.redis.llen(store.key("fixture", "history")) == 1


@pytest.mark.feature("registry-update-skips-ended-execution")
def test_an_explicit_revival_lands_on_an_ended_execution(store: RedisStore, agent: AgentRecord) -> None:
    current = store.start_execution("fixture", agent)
    store.drop_agent("fixture", agent.name, at=10)
    revived = replace(current, pane_id="w9:p1", idle_ticks=0)
    store.revive_agent("fixture", revived)
    assert store.execution("fixture", current.execution_id) == revived
    assert [a.name for a in store.agents("fixture")] == [agent.name]


@pytest.mark.feature("registry-update-skips-ended-execution")
def test_a_revival_onto_a_finished_head_keeps_finished(store: RedisStore, agent: AgentRecord) -> None:
    current = store.start_execution("fixture", agent)
    store.execution_registry.update("fixture", replace(current, state="finished"))
    store.revive_agent("fixture", replace(current, pane_id="w9:p1", state="working"))
    landed = store.execution("fixture", current.execution_id)
    assert landed.state == "finished"
    assert landed.pane_id == "w9:p1"


@pytest.mark.feature("registry-update-skips-ended-execution")
def test_only_a_handoff_that_was_taken_back_lets_a_finished_head_work_again(
    store: RedisStore, agent: AgentRecord
) -> None:
    current = store.start_execution("fixture", agent)
    store.execution_registry.update("fixture", replace(current, state="finished"))
    store.revive_agent("fixture", replace(current, state="working"), taken_back=True)
    assert store.execution("fixture", current.execution_id).state == "working"
    assert [a.state for a in store.agents("fixture")] == ["working"]


@pytest.mark.feature("registry-update-skips-ended-execution")
def test_an_ordinary_write_with_a_different_pane_onto_an_ended_execution_stays_skipped(
    store: RedisStore, agent: AgentRecord
) -> None:
    current = store.start_execution("fixture", agent)
    store.drop_agent("fixture", agent.name, at=10)
    dropped = store.execution("fixture", current.execution_id)
    store.put_agent("fixture", replace(current, pane_id="w9:p1"))
    assert store.execution("fixture", current.execution_id) == dropped
    assert store.agents("fixture") == []


def test_a_revival_of_a_name_moved_to_archive_is_refused_through_revive(store: RedisStore, agent: AgentRecord) -> None:
    first = store.start_execution("fixture", agent)
    store.drop_agent("fixture", agent.name)
    store.start_execution("fixture", replace(agent, name=store.next_name("fixture", "eng")), first.execution_id)
    store.execution_registry.archive("fixture")
    assert not store.execution_registry.named("fixture", agent.name)
    assert store.execution_registry.managed("fixture", agent.name)
    with pytest.raises(SwarmError) as error:
        store.revive_agent("fixture", agent)
    assert str(error.value) == "stale or changed execution identity"


def test_revive_dispatch_declines_a_legacy_write_while_the_name_is_live(store: RedisStore, agent: AgentRecord) -> None:
    store.start_execution("fixture", agent)
    with pytest.raises(SwarmError) as error:
        store.execution_registry._revive_dispatch("fixture", agent, False)
    assert str(error.value) == "stale or changed execution identity"


def test_revive_locks_writes_under_the_swarm_slug(store: RedisStore, agent: AgentRecord) -> None:
    before = set(execution.WRITES)
    store.revive_agent("fixture", agent)
    assert set(execution.WRITES) - before <= {"fixture"}
    assert None not in execution.WRITES


def test_an_explicit_revival_with_a_changed_identity_is_refused(store: RedisStore, agent: AgentRecord) -> None:
    current = store.start_execution("fixture", agent)
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        store.revive_agent("fixture", replace(current, generation=99))
    assert str(error.value) == "stale or changed execution identity"
    assert protected(store) == before
    assert store.execution_identity_conflicts_total("fixture") == 1


def test_a_revived_runtime_target_conflict_bumps_the_revived_slugs_counter(
    store: RedisStore, agent: AgentRecord
) -> None:
    current = store.start_execution(
        "fixture", replace(agent, runtime_backend="kubernetes", runtime_target=target("pod-one"))
    )
    with pytest.raises(SwarmError, match="immutable after binding"):
        store.revive_agent("fixture", replace(current, runtime_target=target("pod-two")))
    assert store.execution_identity_conflicts_total("fixture") == 1


def test_updates_preserve_status_timestamp_until_status_changes(store, agent, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 10)
    current = store.start_execution("fixture", agent)
    key = store.key("fixture", "state-since")
    assert store.redis.hget(key, agent.name) == "10000"
    monkeypatch.setattr(time, "time", lambda: 20)
    store.put_agent("fixture", current)
    assert store.redis.hget(key, agent.name) == "10000"
    store.execution_registry.set_pane("fixture", current.execution_id, "w2:p7")
    assert store.redis.hget(key, agent.name) == "10000"
    current = replace(current, pane_id="w2:p7")
    changed = replace(current, state="finished")
    store.put_agent("fixture", changed)
    assert store.redis.hget(key, agent.name) == "20000"
    assert store.execution("fixture", current.execution_id) == changed


def _legacy_contention(store: RedisStore, monkeypatch: pytest.MonkeyPatch, attempts: list[bool], trips: int) -> None:
    from redis.exceptions import WatchError

    original = store.redis.pipeline

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = original(*args, **kwargs)
        execute = pipe.execute

        def contested() -> Any:
            if not pipe.watching:
                return execute()
            attempts.append(True)
            if len(attempts) <= trips:
                raise WatchError("synthetic competing controller")
            return execute()

        monkeypatch.setattr(pipe, "execute", contested)
        return pipe

    monkeypatch.setattr(store.redis, "pipeline", pipeline)


def _document_contention(store, monkeypatch, attempts, trips):
    from scripts.events.bus import StateConflict

    real = fencing.state.for_store(store, fencing.BUCKET)

    class racing:
        get = staticmethod(real.get)
        create = staticmethod(real.create)

        @staticmethod
        def update(key, value, revision):
            attempts.append(True)
            if len(attempts) <= trips:
                raise StateConflict("synthetic competing controller")
            return real.update(key, value, revision)

    monkeypatch.setattr(fencing.state, "for_store", lambda *a, **k: racing)


def _contended_write(store, agent, operation, current, legacy):
    writes = {
        "start": lambda: store.start_execution("fixture", agent, current.execution_id),
        "update": lambda: store.put_agent("fixture", replace(current, idle_ticks=2)),
        "pane": lambda: store.execution_registry.set_pane("fixture", current.execution_id, "w2:p7"),
        "legacy": lambda: store.put_agent("fixture", legacy),
    }
    return writes[operation]()


def _contend(store, monkeypatch, operation, attempts, trips):
    if operation == "legacy":
        _legacy_contention(store, monkeypatch, attempts, trips)
    else:
        _document_contention(store, monkeypatch, attempts, trips)


EXHAUSTED = {
    "start": fencing.CONTENTION,
    "update": fencing.CONTENTION,
    "pane": fencing.CONTENTION,
    "legacy": "agent registry kept changing; update was not committed",
}


@pytest.mark.parametrize("operation", ["start", "update", "legacy", "pane"])
def test_transaction_contention_is_bounded_and_never_partially_commits(store, agent, monkeypatch, operation):
    current = store.start_execution("fixture", agent)
    legacy = replace(agent, name=store.next_name("fixture", "eng"))
    before = protected(store)
    attempts = []
    tries = 5 if operation == "legacy" else fencing.ATTEMPTS
    _contend(store, monkeypatch, operation, attempts, tries)
    with pytest.raises(SwarmError) as error:
        _contended_write(store, agent, operation, current, legacy)
    assert str(error.value) == EXHAUSTED[operation]
    assert protected(store) == before
    assert len(attempts) == tries


def _recovered(store, operation, result, current, legacy, agent):
    if operation == "start":
        return result.generation == 2 and len(store.executions("fixture", agent.seat)) == 2
    if operation == "update":
        return store.execution("fixture", current.execution_id).idle_ticks == 2
    if operation == "pane":
        return store.execution("fixture", current.execution_id) == replace(current, pane_id="w2:p7")
    return store.redis.hexists(store.key("fixture", "agents"), legacy.name)


@pytest.mark.parametrize("operation", ["start", "update", "legacy", "pane"])
def test_one_contended_transaction_retries_and_commits(store, agent, monkeypatch, operation):
    current = store.start_execution("fixture", agent)
    legacy = replace(agent, name=store.next_name("fixture", "eng"))
    attempts = []
    _contend(store, monkeypatch, operation, attempts, 1)
    result = _contended_write(store, agent, operation, current, legacy)
    assert _recovered(store, operation, result, current, legacy, agent)
    assert len(attempts) == 2


def test_a_pane_write_keeps_every_other_field_and_updates_the_projection(store, agent):
    current = store.start_execution("fixture", replace(agent, pane_id="w1:p1"))
    store.put_agent("fixture", replace(current, state="idle", idle_ticks=3))
    store.execution_registry.set_pane("fixture", current.execution_id, "w2:p7")
    expected = replace(current, state="idle", idle_ticks=3, pane_id="w2:p7")
    assert store.execution("fixture", current.execution_id) == expected
    assert store.agents("fixture") == [expected]


def test_a_pane_write_for_an_unknown_execution_is_refused(store, agent):
    store.start_execution("fixture", agent)
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        store.execution_registry.set_pane("fixture", "missing", "w2:p7")
    assert str(error.value) == "unknown execution identity; display labels cannot identify attempts"
    assert protected(store) == before
    assert store.execution_identity_conflicts_total("fixture") == 1


def test_explicit_local_runtime_identity_is_preserved(store, agent):
    runtime_target = {"server_id": "local-herdr", "process_namespace": "host-one", "pid": 100}
    current = store.start_execution("fixture", replace(agent, runtime_target=runtime_target))
    assert current.runtime_target == runtime_target
    with pytest.raises(SwarmError, match="immutable"):
        store.put_agent("fixture", replace(current, runtime_target={**runtime_target, "pid": 200}))


def test_legacy_writer_cannot_overwrite_concurrent_execution_admission(store, agent, monkeypatch):
    registry = store.execution_registry
    managed = registry.managed
    admitted = []

    def concurrent_admission(slug, name, reader=None):
        result = managed(slug, name) if reader is None else managed(slug, name, reader)
        if not admitted:
            admitted.append(store.start_execution(slug, agent))
        return result

    monkeypatch.setattr(registry, "managed", concurrent_admission)
    with pytest.raises(SwarmError):
        store.put_agent("fixture", agent)
    assert store.agents("fixture") == admitted
    assert store.execution("fixture", admitted[0].execution_id) == admitted[0]


def test_agent_projection_is_compatible_with_the_preceding_strict_reader(store, agent):
    from dataclasses import make_dataclass

    preceding_fields = [
        "name",
        "lane",
        "task",
        "pane_id",
        "harness",
        "account",
        "started_at",
        "state",
        "idle_ticks",
        "model",
        "effort",
        "seat",
        "conversation_id",
        "placement",
        "profile",
        "model_source",
        "model_confidence",
        "profile_decision",
        "input_prompt",
        "input_ticks",
        "choice",
        "launched_at",
        "overlays",
        "launch_timings",
        "route_kind",
    ]
    preceding_record = make_dataclass("PrecedingAgentRecord", preceding_fields)
    current = store.start_execution("fixture", agent)
    raw = json.loads(store.redis.hget(store.key("fixture", "agents"), agent.name))
    prior = preceding_record(**raw)
    assert prior.name == current.name
    assert prior.task == current.task
    assert prior.seat == current.seat
    assert prior.state == current.state
    assert store.agents("fixture") == [current]


def test_hive_ownership_survives_execution_updates_without_changing_the_legacy_projection(store, agent):
    current = store.start_execution("fixture", replace(agent, hive="member-one"))
    assert store.agents("fixture")[0].hive == "member-one"
    assert "hive" not in json.loads(store.redis.hget(store.key("fixture", "agents"), current.name))
    store.put_agent("fixture", replace(current, idle_ticks=2))
    assert store.agents("fixture")[0].hive == "member-one"


def test_execution_records_saved_before_hive_ownership_load_with_an_empty_hive(store, agent):
    current = store.start_execution("fixture", agent)

    def drop_hive(doc):
        row = {k: v for k, v in doc["executions"][current.execution_id].items() if k != "hive"}
        doc["executions"][current.execution_id] = row

    fencing.write(store, "fixture", drop_hive)
    assert store.agents("fixture")[0].hive == ""


def test_desired_route_survives_execution_updates_without_changing_the_legacy_projection(store, agent):
    current = store.start_execution("fixture", replace(agent, desired_route_kind="interactive"))
    assert store.agents("fixture")[0].desired_route_kind == "interactive"
    assert "desired_route_kind" not in json.loads(store.redis.hget(store.key("fixture", "agents"), current.name))
    store.put_agent("fixture", replace(current, idle_ticks=2))
    assert store.agents("fixture")[0].desired_route_kind == "interactive"


def test_desired_route_on_a_local_record_lives_in_its_own_hash(store, agent):
    master = replace(agent, desired_route_kind="interactive")
    routes = store.key("fixture", "desired-routes")
    store.put_agent("fixture", master)
    assert store.redis.hget(routes, master.name) == "interactive"
    assert store.agents("fixture")[0].desired_route_kind == "interactive"
    store.put_agent("fixture", replace(master, desired_route_kind=""))
    assert not store.redis.hexists(routes, master.name)
    assert store.agents("fixture")[0].desired_route_kind == ""
    store.put_agent("fixture", master)
    store.drop_agent("fixture", master.name)
    assert not store.redis.hexists(routes, master.name)


def test_a_controller_admission_without_the_route_hash_reads_the_desired_route_from_its_execution(store, agent):
    current = store.start_execution("fixture", replace(agent, desired_route_kind="interactive"))
    store.redis.hdel(store.key("fixture", "desired-routes"), current.name)
    assert store.agents("fixture")[0].desired_route_kind == "interactive"


@pytest.mark.parametrize(
    "changes",
    [
        {"execution_id": "exe-unadmitted"},
        {"hive": "member-one"},
        {"generation": 1},
        {"runtime_target": {"pid": 1}},
        {"runtime_backend": "unsupported"},
    ],
)
def test_unadmitted_identity_fields_cannot_use_legacy_writer(store, agent, changes):
    before = protected(store)
    with pytest.raises(SwarmError):
        store.put_agent("fixture", replace(agent, **changes))
    assert protected(store) == before


def test_legacy_status_timestamp_changes_only_with_observed_status(store, agent, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 1)
    store.put_agent("fixture", agent)
    key = store.key("fixture", "state-since")
    assert store.redis.hget(key, agent.name) == "1000"
    monkeypatch.setattr(time, "time", lambda: 2)
    store.put_agent("fixture", replace(agent, model="new-model"))
    assert store.redis.hget(key, agent.name) == "1000"
    store.put_agent("fixture", replace(agent, idle_ticks=1))
    assert store.redis.hget(key, agent.name) == "2000"


@pytest.mark.parametrize("uid", [None, 1, False])
def test_pod_uid_requires_a_string(store, agent, uid):
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        store.start_execution("fixture", replace(agent, runtime_backend="kubernetes", runtime_target=target(uid)))
    assert str(error.value) == "runtime target identity must be a string"
    assert protected(store) == before


def test_local_pid_one_and_scope_fields_survive_admission(store, agent):
    target = {"server_id": "server", "process_namespace": "namespace", "pid": 1}
    current = store.start_execution("fixture", replace(agent, runtime_target=target))
    assert store.execution("fixture", current.execution_id).runtime_target == target


def test_runtime_binding_refuses_removing_a_local_scope_field(store, agent):
    current = store.start_execution("fixture", replace(agent, runtime_target={"server_id": "server"}))
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        store.put_agent("fixture", replace(current, runtime_target={}))
    assert str(error.value) == "runtime target identity is immutable after binding"
    assert protected(store) == before


def test_separate_swarm_history_never_fills_another_projection(store, agent):
    current = store.start_execution("fixture", agent)
    store.create(SwarmConfig("another", "agentihooks", 1, 0))
    assert store.execution_occupants("another") == {}
    assert store.executions("another", agent.seat) == []
    with pytest.raises(SwarmError):
        store.execution("another", current.execution_id)
    assert store.execution_identity_conflicts_total("fixture") == 0
    assert store.execution_identity_conflicts_total("another") == 1


def test_registered_agent_from_another_swarm_is_refused(store, agent):
    store.create(SwarmConfig("another", "agentihooks", 1, 0))
    foreign = store.next_name("another", "eng")
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        store.start_execution("fixture", replace(agent, name=foreign))
    assert str(error.value) == "execution requires a registered canonical agent name"
    assert protected(store) == before


@pytest.mark.parametrize("field", ["pod_name", "pod_namespace"])
def test_unbound_uid_never_hides_a_changed_runtime_target(store, agent, field):
    current = store.start_execution("fixture", replace(agent, runtime_backend="kubernetes", runtime_target=target()))
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        store.put_agent("fixture", replace(current, runtime_target={**target("pod-one"), field: "other"}))
    assert str(error.value) == "runtime target identity is immutable after binding"
    assert protected(store) == before


@pytest.mark.parametrize("changed_key", ["executions", "agents"])
def test_legacy_write_retries_when_its_observed_state_changes(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch, changed_key: str
) -> None:
    store.put_agent("fixture", agent)
    key = store.key("fixture", changed_key)
    watched = []
    original = store.redis.pipeline

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = original(*args, **kwargs)
        execute = pipe.execute

        def competing_commit() -> Any:
            if not pipe.watching:
                return execute()
            watched.append(True)
            if len(watched) == 1:
                if changed_key == "executions":
                    store.start_execution("fixture", agent)
                else:
                    store.redis.hset(key, agent.name, json.dumps(asdict(replace(agent, idle_ticks=1))))
            return execute()

        monkeypatch.setattr(pipe, "execute", competing_commit)
        return pipe

    monkeypatch.setattr(store.redis, "pipeline", pipeline)
    if changed_key == "executions":
        with pytest.raises(SwarmError) as error:
            store.put_agent("fixture", replace(agent, model="new"))
        assert str(error.value) == "stale or changed execution identity"
        assert json.loads(store.redis.hget(store.key("fixture", "agents"), agent.name))["model"] == ""
    else:
        monkeypatch.setattr(time, "time", lambda: 20)
        store.put_agent("fixture", agent)
        assert len(watched) == 2
        assert store.redis.hget(store.key("fixture", "state-since"), agent.name) == "20000"


def test_stale_update_cannot_overwrite_a_concurrent_replacement(store, agent, monkeypatch):
    current = store.start_execution("fixture", agent)
    check_uid = store.execution_registry.check_uid
    replacements = []

    def replace_after_read(slug, record, reader):
        check_uid(slug, record, reader)
        if not replacements:
            replacements.append(True)
            replacements[0] = store.start_execution(slug, agent, current.execution_id)

    monkeypatch.setattr(store.execution_registry, "check_uid", replace_after_read)
    with pytest.raises(SwarmError) as error:
        store.put_agent("fixture", replace(current, idle_ticks=1))
    assert str(error.value) == "stale or changed execution identity"
    assert store.agents("fixture") == replacements
    assert store.execution("fixture", current.execution_id) == current
    assert store.executions("fixture", agent.seat) == [current, replacements[0]]


HIVE_TARGET = {"host_id": "hive", "process_namespace": "boot/pid:[1]", "pid": 7, "pid_start": 9}


def test_a_write_read_before_the_hive_ack_keeps_the_recorded_launch_binding(store, agent):
    stale = store.start_execution("fixture", replace(agent, state="launching", runtime_target={"host_id": "hive"}))
    bound = replace(
        stale,
        state="working",
        runtime_target=HIVE_TARGET,
        pane_id="w1:p2",
        account="acct",
        model="opus",
        effort="high",
        profile_decision={"profile": "engineer"},
        launched_at=456,
        launch_timings={"spawn": 1},
        overlays=["frontend"],
    )
    store.put_agent("fixture", bound)
    store.put_agent("fixture", replace(stale, state="finished"))
    assert store.execution("fixture", stale.execution_id) == replace(bound, state="finished")
    assert store.execution_identity_conflicts_total("fixture") == 0


def test_a_write_read_before_the_hive_ack_on_another_host_is_refused(store, agent):
    stale = store.start_execution("fixture", replace(agent, state="launching", runtime_target={"host_id": "other"}))
    store.put_agent("fixture", replace(stale, state="working", runtime_target={**HIVE_TARGET, "host_id": "other"}))
    before = protected(store)
    with pytest.raises(SwarmError) as error:
        store.put_agent("fixture", replace(stale, state="finished", runtime_target={"host_id": "hive"}))
    assert str(error.value) == "runtime target identity is immutable after binding"
    assert protected(store) == before


def test_a_write_before_any_hive_ack_keeps_its_own_launch_fields(store, agent):
    stale = store.start_execution("fixture", replace(agent, state="launching", runtime_target={"host_id": "hive"}))
    written = replace(stale, pane_id="w1:p2", model="opus")
    store.put_agent("fixture", written)
    assert store.execution("fixture", stale.execution_id) == written


def test_the_hive_ack_binds_the_full_target_over_the_host_only_target(store, agent):
    stale = store.start_execution("fixture", replace(agent, state="launching", runtime_target={"host_id": "hive"}))
    store.put_agent("fixture", replace(stale, state="working", runtime_target=HIVE_TARGET, pane_id="w1:p2"))
    assert store.execution("fixture", stale.execution_id).runtime_target == HIVE_TARGET


@pytest.mark.parametrize("layout", ["document", "records"])
@pytest.mark.parametrize("query", ["get", "records", "occupants", "managed", "agents", "hive"])
def test_registry_queries_use_record_port(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch, query: str, layout: str
) -> None:
    from scripts.swarm import fencing

    current = store.start_execution("fixture", agent)
    if layout == "records":
        fencing.migrate_records(store, "fixture", writers_upgraded=True)

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("registry read the whole fencing document")

    if layout == "records":
        monkeypatch.setattr(fencing.WholeDocumentRecords, "sections", forbidden)

    monkeypatch.setattr(fencing, "read", forbidden)
    registry = store.execution_registry
    if query == "hive":
        assert registry.hive("fixture", agent.name) == current.hive
    elif query == "get":
        assert registry.get("fixture", current.execution_id) == current
    elif query == "managed":
        assert registry.managed("fixture", agent.name)
    elif query == "occupants":
        assert registry.occupants("fixture") == {current.seat: current}
    else:
        assert getattr(registry, query)("fixture") == [current]


def give_member(store: RedisStore, execution_id: str, member: str) -> None:
    def seed(doc: dict[str, Any]) -> None:
        doc["executions"][execution_id] = {**doc["executions"][execution_id], "member": member}

    fencing.write(store, "fixture", seed)


def stored_row(store: RedisStore, execution_id: str) -> dict[str, Any]:
    return fencing.read_executions(store, "fixture")[execution_id]


@pytest.mark.feature("agent-record-member-read-only")
def test_a_stored_member_is_kept_by_every_registry_read_and_update(store: RedisStore, agent: AgentRecord) -> None:
    current = store.start_execution("fixture", agent)
    give_member(store, current.execution_id, "hive-0")
    held = replace(current, member="hive-0")
    registry = store.execution_registry
    assert store.agents("fixture") == [held]
    assert registry.records("fixture") == [held]
    assert registry.occupants("fixture") == {held.seat: held}
    assert store.execution("fixture", held.execution_id) == held
    store.put_agent("fixture", replace(store.agents("fixture")[0], idle_ticks=2))
    assert store.agents("fixture") == [replace(held, idle_ticks=2)]
    assert stored_row(store, held.execution_id)["member"] == "hive-0"
    assert "member" not in json.loads(store.redis.hget(store.key("fixture", "agents"), held.name))


@pytest.mark.feature("agent-record-member-read-only")
def test_a_stored_record_without_a_member_decodes_to_an_empty_member(store: RedisStore, agent: AgentRecord) -> None:
    current = store.start_execution("fixture", agent)

    def drop_member(doc: dict[str, Any]) -> None:
        doc["executions"][current.execution_id].pop("member", None)

    fencing.write(store, "fixture", drop_member)
    assert store.agents("fixture")[0].member == ""
    assert store.execution("fixture", current.execution_id).member == ""


@pytest.mark.feature("agent-record-member-read-only")
def test_the_claim_authority_and_the_retired_master_row_accept_a_member(store: RedisStore, agent: AgentRecord) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.swarm import master_launch
    from scripts.swarm_v2.authority import TaskAuthority

    current = store.start_execution("fixture", agent)
    give_member(store, current.execution_id, "hive-0")
    held = replace(current, member="hive-0")
    authority = TaskAuthority(store, cast(Any, SimpleNamespace(slug="fixture")), Mock())
    assert authority._execution(fencing.read_live(store, "fixture"), current.execution_id) == held
    ended = {**asdict(replace(held, execution_id="")), "reason": "retired", "ended_at": 5}
    assert master_launch._ended(store, "fixture", ended).member == "hive-0"


RECORD_WRITES = ["start", "update", "pane", "launch", "ended orphan", "restored orphan"]


@pytest.mark.feature("agent-record-member-read-only")
@pytest.mark.parametrize("write", RECORD_WRITES)
def test_an_execution_written_now_holds_no_member_key_for_an_older_strict_reader(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch, write: str
) -> None:
    from unittest.mock import Mock

    current = store.start_execution("fixture", agent)
    registry = store.execution_registry
    assert current.member == ""
    if write == "update":
        store.put_agent("fixture", replace(current, idle_ticks=2))
    elif write == "pane":
        registry.set_pane("fixture", current.execution_id, "w1:p2")
    elif write == "launch":
        assert registry.set_launch("fixture", current.execution_id, {"model": "opus"})
    elif write == "ended orphan":
        store.redis.hdel(store.key("fixture", "agents"), current.name)
        assert registry.end_orphan("fixture", current, 1000)
    elif write == "restored orphan":
        monkeypatch.setattr(store, "listed", Mock(side_effect=[set(), {current.name}]))
        assert not registry.end_orphan("fixture", current, 1000)
    row = stored_row(store, current.execution_id)
    assert "member" not in row
    assert set(asdict(current)) - set(row) == {"member"}
    assert row["state"] == ("ended" if write == "ended orphan" else "working")
    projected = store.redis.hget(store.key("fixture", "agents"), current.name)
    assert "member" not in json.loads(projected or "{}")


@pytest.mark.feature("agent-record-member-read-only")
def test_a_renamed_agent_row_holds_no_member_key(store: RedisStore) -> None:
    from scripts.swarm import rename

    old = AgentRecord("fixture-eng-1", "eng", "task", seat="eng-1@fixture", started_at=123)
    store.put_agent("fixture", old)
    new = store.next_name("fixture", "eng")
    rename._move_agent(store, "fixture", old, new, 200)
    assert old.member == ""
    assert "member" not in json.loads(store.redis.hget(store.key("fixture", "agents"), new))
    assert [found.name for found in store.agents("fixture")] == [new]


@pytest.mark.feature("agent-record-member-read-only")
@pytest.mark.parametrize("parked_by", ["a member tick", "a refused stop"])
def test_a_parked_stop_holds_no_member_key(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch, parked_by: str
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.hive import execution_stop
    from scripts.hub import reconciler

    current = store.start_execution("fixture", agent)
    if parked_by == "a member tick":
        monkeypatch.setenv(reconciler.BIND_ENV, "1")
        config = Mock(from_environ=Mock(return_value=SimpleNamespace(backend="nats")))
        monkeypatch.setattr(reconciler, "BusConfig", config)
        assert reconciler.stop_admitted("fixture", current, "idle", store=store) == execution_stop.PENDING
    else:
        monkeypatch.setattr(reconciler, "stop_admitted", Mock(return_value=execution_stop.FAILED))
        assert reconciler.stop_dropped(store, "fixture", current, "idle") == execution_stop.FAILED
    held = json.loads(store.redis.hget(store.key("fixture", reconciler.PENDING_STOPS), current.execution_id))
    assert "member" not in held["agent"]
    assert AgentRecord(**held["agent"]) == current
    assert current.member == ""


@pytest.mark.feature("agent-record-member-read-only")
def test_a_failed_launch_cleanup_holds_no_member_key(store: RedisStore, agent: AgentRecord) -> None:
    from unittest.mock import Mock

    from scripts.hive.orders import Consumer, LaunchOrder
    from scripts.swarm_v2.runtime.base import Outcome, Status

    current = store.start_execution("fixture", agent)
    runtime = Mock()
    runtime.terminate.return_value = Outcome("terminate", Status.OK, "local")
    consumer = Consumer(store.redis, "host", runtime)
    order = LaunchOrder(
        "fixture", current.execution_id, 1, "engineer", "eng", "task", "", "claude", "subscription", "", 1, 9999, "host"
    )
    failed = Outcome("spawn", Status.REFUSED, "local", {"pane_id": "w1:p2"}, "exited")
    ack = consumer._failed_spawn(order, current, failed)
    assert ack is not None and ack.execution == {"pane_id": "w1:p2"}
    cleanup = json.loads(store.redis.hget(consumer.orders.receipt(order), "cleanup"))
    assert "member" not in cleanup["agent"]
    runtime.terminate.assert_called_once_with(replace(current, pane_id="w1:p2", member=""))
