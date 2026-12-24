from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import execution, fencing, lease
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, SwarmError

pytestmark = pytest.mark.unit


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("fixture", "agentihooks", 1, 0))
    return store


@pytest.fixture
def agent(store: RedisStore) -> AgentRecord:
    return AgentRecord(store.next_name("fixture", "eng"), "eng", "task", seat="eng-1@fixture", started_at=123)


class _CountingLock:
    def __init__(self, lock: Any, acquires: list[int]) -> None:
        self._lock = lock
        self._acquires = acquires

    def __enter__(self) -> Any:
        self._acquires.append(1)
        return self._lock.__enter__()

    def __exit__(self, *exc: object) -> Any:
        return self._lock.__exit__(*exc)


def _watched(monkeypatch: pytest.MonkeyPatch) -> tuple[list[int], list[int]]:
    acquires: list[int] = []
    writes: list[int] = []
    real_writes = execution._writes
    real_write = fencing.write

    def counting_writes(slug: str) -> Any:
        return _CountingLock(real_writes(slug), acquires)

    def counting_write(store_arg: Any, slug: str, change: Any, fence: Any = None) -> Any:
        writes.append(1)
        return real_write(store_arg, slug, change, fence)

    monkeypatch.setattr(execution, "_writes", counting_writes)
    monkeypatch.setattr(fencing, "write", counting_write)
    return acquires, writes


def _reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    reads: list[int] = []
    real_decode = fencing._decode

    def counting_decode(raw: Any) -> Any:
        reads.append(1)
        return real_decode(raw)

    monkeypatch.setattr(fencing, "_decode", counting_decode)
    return reads


@pytest.mark.parametrize("layout", ["document", "records"])
@pytest.mark.parametrize("holding", [False, True])
@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_an_unchanged_put_skips_the_write_lock_and_the_fenced_document_read(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch, layout: str, holding: bool
) -> None:
    current = store.start_execution("fixture", agent)
    if layout == "records":
        fencing.migrate_records(store, "fixture", writers_upgraded=True)
    held = lease.acquire(store, "fixture", "controller") if holding else None
    if holding:
        assert held is not None
    reads = _reads(monkeypatch)
    acquires, writes = _watched(monkeypatch)
    token = lease.EPOCH.set(held)  # pyright: ignore[reportArgumentType]
    try:
        store.put_agent("fixture", current)
    finally:
        lease.EPOCH.reset(token)

    assert len(acquires) == (2 if layout == "document" else 0)
    assert len(writes) == (1 if layout == "document" else 0)
    assert len(reads) == (1 if layout == "document" else 0)
    assert store.execution("fixture", current.execution_id) == current


@pytest.mark.parametrize("layout", ["document", "records"])
@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_a_changed_put_still_takes_the_locked_path(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    current = store.start_execution("fixture", agent)
    if layout == "records":
        fencing.migrate_records(store, "fixture", writers_upgraded=True)
    acquires, writes = _watched(monkeypatch)

    store.put_agent("fixture", replace(current, idle_ticks=2))

    assert len(acquires) >= 1
    assert len(writes) >= 1
    assert store.execution("fixture", current.execution_id).idle_ticks == 2


@pytest.mark.feature("agent-record-older-copy-never-wins")
def test_no_agent_write_of_a_tick_or_a_launch_asks_the_store_more_often(store: RedisStore, agent: AgentRecord) -> None:
    current = store.start_execution("fixture", agent)
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    registry = store.execution_registry
    writes: dict[str, Callable[[], object]] = {
        "changed put": lambda: store.put_agent("fixture", replace(current, idle_ticks=2)),
        "launch": lambda: registry.set_launch("fixture", current.execution_id, {"launched_at": 5}),
        "pane": lambda: registry.set_pane("fixture", current.execution_id, "w1:p2"),
    }
    asked = {}
    for name, write in writes.items():
        before = store.redis.server.requests
        write()
        asked[name] = store.redis.server.requests - before

    before_the_list_row_read_the_registry = {"changed put": 10, "launch": 7, "pane": 7}
    assert {name: asked[name] <= most for name, most in before_the_list_row_read_the_registry.items()} == {
        "changed put": True,
        "launch": True,
        "pane": True,
    }, asked


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_an_unmanaged_legacy_put_still_takes_the_locked_path(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    acquires, _ = _watched(monkeypatch)

    store.put_agent("fixture", agent)

    assert len(acquires) >= 1


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_a_binding_or_uid_conflict_still_takes_the_locked_path(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = store.start_execution("fixture", replace(agent, runtime_target={"host_id": "host"}))
    acquires, writes = _watched(monkeypatch)

    with pytest.raises(SwarmError, match="immutable"):
        store.put_agent("fixture", replace(current, runtime_target={"host_id": "host", "pid": 1}))

    assert len(acquires) >= 1
    assert len(writes) >= 1


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_invalid_rejects_an_unknown_runtime_backend(agent: AgentRecord) -> None:
    assert execution._invalid("fixture", replace(agent, runtime_backend="docker")) is True


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_invalid_accepts_a_valid_kubernetes_target(agent: AgentRecord) -> None:
    pod = replace(agent, runtime_backend="kubernetes", runtime_target={"pod_namespace": "ns", "pod_name": "pod"})

    assert execution._invalid("fixture", pod) is False


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_invalid_rejects_an_incomplete_kubernetes_target(agent: AgentRecord) -> None:
    pod = replace(agent, runtime_backend="kubernetes", runtime_target={"pod_namespace": "ns"})

    assert execution._invalid("fixture", pod) is True


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_invalid_rejects_a_seat_outside_the_swarm(agent: AgentRecord) -> None:
    assert execution._invalid("fixture", replace(agent, seat="eng-1@other")) is True


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_binding_conflict_flags_a_changed_identity_field() -> None:
    assert execution._binding_conflict({"host_id": "host"}, {"host_id": "host", "pid": 1}) is True


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_an_unchanged_put_forces_a_locally_finished_record_through_the_fast_path(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = store.start_execution("fixture", agent)
    fencing.write(store, "fixture", lambda doc: doc["executions"][current.execution_id].update(state="finished"))
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    acquires, writes = _watched(monkeypatch)

    store.put_agent("fixture", current)

    assert acquires == []
    assert writes == []
    assert store.execution("fixture", current.execution_id).state == "finished"


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_an_unchanged_put_syncs_launch_binding_fields_on_a_read_before_ack(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = store.start_execution("fixture", agent)
    bound_target = {"host_id": "host", "process_namespace": "ns", "pid": 5, "pid_start": 1000}
    fencing.write(
        store, "fixture", lambda doc: doc["executions"][current.execution_id].update(runtime_target=bound_target)
    )
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    acquires, writes = _watched(monkeypatch)

    store.put_agent("fixture", replace(current, runtime_target={"host_id": "host"}))

    assert acquires == []
    assert writes == []
    assert store.execution("fixture", current.execution_id).runtime_target == bound_target


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_an_unchanged_put_with_a_bound_pod_uid_still_takes_the_locked_path(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    pod_agent = AgentRecord(
        store.next_name("fixture", "eng"),
        "eng",
        "task",
        seat="eng-1@fixture",
        started_at=123,
        runtime_backend="kubernetes",
        runtime_target={"pod_namespace": "ns", "pod_name": "pod", "pod_uid": "uid-1"},
    )
    current = store.start_execution("fixture", pod_agent)
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    acquires, _ = _watched(monkeypatch)

    store.put_agent("fixture", current)

    assert len(acquires) >= 1


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_a_fenced_head_with_no_matching_execution_row_still_takes_the_locked_path(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = store.start_execution("fixture", agent)
    calls: list[str] = []

    class _MissingRow:
        def record(self, slug: str, section: str, key: str) -> Any:
            if section == fencing.BY_SEAT:
                return SimpleNamespace(value=current.execution_id)
            return None

    def fake_records(store_arg: Any, slug: str) -> Any:
        calls.append(slug)
        return _MissingRow()

    monkeypatch.setattr(execution.fencing, "records", fake_records)
    acquires, _ = _watched(monkeypatch)

    store.put_agent("fixture", current)

    assert calls == ["fixture"]
    assert len(acquires) >= 1


@pytest.mark.parametrize("head", [None, "exe-moved"])
@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_an_initial_seat_head_mismatch_takes_the_locked_path(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch, head: str | None
) -> None:
    current = store.start_execution("fixture", agent)
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    port = fencing.records(store, "fixture")

    def read_record(slug: str, section: str, key: str) -> Any:
        if section == fencing.BY_SEAT:
            return None if head is None else SimpleNamespace(value=head, revision=1)
        return port.record(slug, section, key)

    monkeypatch.setattr(execution.fencing, "records", lambda store_arg, slug: SimpleNamespace(record=read_record))
    acquires, writes = _watched(monkeypatch)

    store.put_agent("fixture", current)

    assert acquires == [1, 1]
    assert writes == [1]
    assert store.execution("fixture", current.execution_id) == current


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_an_immutable_record_change_takes_the_locked_path(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = store.start_execution("fixture", agent)
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    acquires, writes = _watched(monkeypatch)

    with pytest.raises(SwarmError):
        store.put_agent("fixture", replace(current, task="other"))

    assert acquires == [1, 1]
    assert writes == [1]
    assert store.execution("fixture", current.execution_id) == current


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_invalid_rejects_a_non_dict_runtime_target(agent: AgentRecord) -> None:
    assert execution._invalid("fixture", replace(agent, runtime_target="bad")) is True


@pytest.mark.parametrize("layout", ["document", "records"])
@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_a_stale_controller_epoch_raises_the_same_way_on_both_paths(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    current = store.start_execution("fixture", agent)
    if layout == "records":
        fencing.migrate_records(store, "fixture", writers_upgraded=True)
    token = lease.EPOCH.set(5)  # pyright: ignore[reportArgumentType]
    try:
        with pytest.raises(SwarmError, match=lease.STALE):
            store.put_agent("fixture", current)
        with pytest.raises(SwarmError, match=lease.STALE):
            store.put_agent("fixture", replace(current, idle_ticks=2))
    finally:
        lease.EPOCH.reset(token)


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_an_occupant_that_moves_between_the_check_reads_still_takes_the_locked_path(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = store.start_execution("fixture", agent)
    moved = replace(current, execution_id="exe-moved")
    seen: list[int] = []

    class _MovingHead:
        def record(self, slug: str, section: str, key: str) -> Any:
            if section == fencing.BY_SEAT:
                seen.append(1)
                value = current.execution_id if len(seen) == 1 else moved.execution_id
                return SimpleNamespace(value=value, revision=len(seen))
            return SimpleNamespace(value=asdict(current if key == current.execution_id else moved), revision=1)

    monkeypatch.setattr(execution.fencing, "records", lambda store_arg, slug: _MovingHead())
    acquires, _ = _watched(monkeypatch)

    store.put_agent("fixture", current)

    assert len(acquires) >= 1


@pytest.mark.parametrize("layout", ["document", "records"])
@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_an_invalid_put_under_a_stale_epoch_raises_the_locked_paths_error(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    current = store.start_execution("fixture", agent)
    if layout == "records":
        fencing.migrate_records(store, "fixture", writers_upgraded=True)
    token = lease.EPOCH.set(5)  # pyright: ignore[reportArgumentType]
    try:
        with pytest.raises(SwarmError, match="unsupported runtime backend"):
            store.put_agent("fixture", replace(current, runtime_backend="docker"))
    finally:
        lease.EPOCH.reset(token)


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_a_row_that_changes_between_the_check_reads_still_takes_the_locked_path(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = store.start_execution("fixture", agent)
    calls = {"row": 0}

    class _ChangingRow:
        def record(self, slug: str, section: str, key: str) -> Any:
            if section == fencing.BY_SEAT:
                return SimpleNamespace(value=current.execution_id, revision=1)
            calls["row"] += 1
            return SimpleNamespace(value=asdict(current), revision=calls["row"])

    monkeypatch.setattr(execution.fencing, "records", lambda store_arg, slug: _ChangingRow())
    acquires, _ = _watched(monkeypatch)

    store.put_agent("fixture", current)

    assert len(acquires) >= 1


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_a_document_layout_put_does_not_precheck_the_whole_document(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = store.start_execution("fixture", agent)

    def refused_read(*args: Any) -> Any:
        pytest.fail("document layout must go directly to the locked path")

    monkeypatch.setattr(fencing.WholeDocumentRecords, "record", refused_read)
    monkeypatch.setattr(execution.ExecutionRegistry, "_unchanged", refused_read)
    acquires, writes = _watched(monkeypatch)

    store.put_agent("fixture", current)

    assert acquires == [1, 1]
    assert writes == [1]


@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_a_lease_that_moves_during_the_check_takes_the_locked_path(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = store.start_execution("fixture", agent)
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    held = lease.acquire(store, "fixture", "controller")
    assert held is not None
    port = fencing.records(store, "fixture")
    calls: list[str] = []

    class MovingLease:
        def record(self, slug: str, section: str, key: str) -> Any:
            row = port.record(slug, section, key)
            calls.append(section)
            if len(calls) == 4:
                fencing.write(store, slug, lambda doc: doc["lease"].update(owner="replacement"))
            return row

    monkeypatch.setattr(execution.fencing, "records", lambda store_arg, slug: MovingLease())
    acquires, _ = _watched(monkeypatch)
    token = lease.EPOCH.set(held)  # pyright: ignore[reportArgumentType]
    try:
        with pytest.raises(SwarmError, match=lease.STALE):
            store.put_agent("fixture", current)
    finally:
        lease.EPOCH.reset(token)

    assert acquires == [1, 1]
    assert calls == [fencing.BY_SEAT, "executions", fencing.BY_SEAT, "executions"]


@pytest.mark.parametrize("revive", [False, True])
@pytest.mark.feature("execution-put-unchanged-skips-lock")
def test_an_ended_record_is_retained_unless_revival_is_explicit(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch, revive: bool
) -> None:
    current = store.start_execution("fixture", agent)
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    store.drop_agent("fixture", current.name, at=10)
    dropped = store.execution("fixture", current.execution_id)
    incoming = replace(current, pane_id="w9:p1", idle_ticks=2)
    acquires, writes = _watched(monkeypatch)

    if revive:
        store.revive_agent("fixture", incoming)
    else:
        store.put_agent("fixture", incoming)

    assert len(acquires) == int(revive)
    assert len(writes) == int(revive)
    assert store.execution("fixture", current.execution_id) == (incoming if revive else dropped)
    assert [item.name for item in store.agents("fixture")] == ([incoming.name] if revive else [])
