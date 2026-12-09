import copy
import os
from contextlib import nullcontext
from threading import Event, RLock
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import capacity, quota_notice, tick, timing
from scripts.tick import cpu_worker, engine, pool, quota_compute, quota_path, registry
from scripts.tick.deadline import Deadline
from scripts.tick.ports.records import RevisionConflict
from scripts.tick.step import Context, Result
from tests.tick.test_quota_off_placer import View


@pytest.fixture
def parent(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    lock = RLock()
    state: dict[str, Any] = {
        "numeric": {"quota": 80, "reservation": 1, "account": "pool"},
        "details": {"host": {"room": 2}, "held": {}},
        "rows": {"one": {"id": "one", "done": False}},
        "ready": {"eng": [{"id": "one"}]},
        "previous": {"at": 1},
        "config": "same",
        "panic": None,
        "heads": "same",
        "clock": 0.0,
    }
    events: list[str] = []

    def gathered(*args: Any) -> dict[str, Any]:
        assert args == ("quota", "same", store, None, runtime, 1000)
        assert getattr(lock, "_is_owned")()
        events.append("gather")
        return copy.deepcopy(
            {
                "rows": state["rows"],
                "ready": state["ready"],
                "previous": state["previous"],
                "agents": [],
                "demand": {},
                "requirements": {},
                "skipped": [],
            }
        )

    def snapshot(*args: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        assert args == ("same", [], 1.0, {}, {})
        assert getattr(lock, "_is_owned")()
        return copy.deepcopy(state["numeric"]), copy.deepcopy(state["details"])

    def accept(decision: Any, details: Any) -> Any:
        assert decision == {"capacity": 2}
        assert details == state["details"]
        assert getattr(lock, "_is_owned")()
        events.append("accept")
        return decision

    def applied(*args: Any) -> list[str]:
        assert args[:6] == ("quota", "same", store, None, runtime, 1000)
        assert args[6] == {
            "rows": state["rows"],
            "ready": state["ready"],
            "previous": state["previous"],
            "agents": [],
            "demand": {},
            "requirements": {},
            "skipped": [],
            "decision": {"capacity": 2},
        }
        assert getattr(lock, "_is_owned")()
        events.append("apply")
        return ["capacity changed"]

    def notices(*args: Any) -> list[str]:
        assert args == ("quota", store, 1000)
        assert getattr(lock, "_is_owned")()
        assert os.getpid() == controller
        events.append("notices")
        return ["quota warning"]

    controller = os.getpid()
    monkeypatch.setattr(tick, "PLACING", lock)

    def panic_state(found_store: Any, slug: str) -> Any:
        assert found_store is store
        assert slug == "quota"
        return state["panic"]

    monkeypatch.setattr(tick.panic, "state", panic_state)
    monkeypatch.setattr(capacity, "prepare", gathered)
    monkeypatch.setattr(capacity, "apply", applied)
    monkeypatch.setattr(quota_notice, "notices", notices)

    def configured(slug: str) -> Any:
        assert slug == "quota"
        return state["config"]

    store = SimpleNamespace(
        config=configured,
        key=lambda *args: "heads",
        redis=SimpleNamespace(get=lambda key: state["heads"], smembers=lambda key: set()),
    )
    runtime = SimpleNamespace(
        quota_capacity=Mock(side_effect=AssertionError("inline computation")),
        quota_snapshot=snapshot,
        quota_accept=accept,
    )
    return SimpleNamespace(state=state, events=events, store=store, runtime=runtime, lock=lock, controller=controller)


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_fresh_quota_applies_under_parent_lock_after_unlocked_worker_wait(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = Deadline.after(10)
    record: dict[str, Any] = {}
    measured = Mock(return_value=nullcontext(record))
    kept = Mock()
    monkeypatch.setattr(timing, "step", measured)
    monkeypatch.setattr(timing, "keep", kept)

    def run(job: str, payload: Any, deadline: Deadline) -> Any:
        assert not getattr(parent.lock, "_is_owned")()
        assert job == quota_compute.JOB
        assert deadline is budget
        assert payload == parent.state["numeric"]
        assert "environment" not in payload
        parent.events.append("compute")
        return SimpleNamespace(value={"capacity": 2}, pid=parent.controller + 1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    actions = getattr(quota_notice, "refresh")("quota", "same", parent.store, None, parent.runtime, 1000, budget)

    assert actions == ["capacity changed", "quota warning"]
    assert parent.events == ["gather", "compute", "gather", "accept", "apply", "notices"]
    assert record == {"worker_pid": parent.controller + 1, "worker_cpu_s": 0.1}
    measured.assert_called_once_with("quota worker")
    kept.assert_called_once_with()
    parent.runtime.quota_capacity.assert_not_called()


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_legacy_quota_runtime_forwards_parent_calls_under_lock(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy = SimpleNamespace()
    worker = Mock(side_effect=AssertionError("legacy runtime has no worker snapshot"))

    def apply(*args: Any) -> list[str]:
        assert getattr(parent.lock, "_is_owned")()
        assert args == ("quota", "same", parent.store, None, legacy, 1000)
        return ["legacy capacity"]

    monkeypatch.setattr(capacity, "apply", apply)
    monkeypatch.setattr(cpu_worker.WORKER, "run", worker)

    actions = quota_path.refresh("quota", "same", parent.store, None, legacy, 1000, Deadline.after(10))

    assert actions == ["legacy capacity", "quota warning"]
    assert parent.events == ["notices"]
    worker.assert_not_called()


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("changed", ["quota", "reservation", "account", "heads", "capacity", "task", "config", "panic"])
def test_changed_quota_authority_discards_reply_without_parent_application(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    def run(*args: Any) -> Any:
        if changed in {"quota", "reservation", "account"}:
            parent.state["numeric"][changed] = "changed"
        elif changed == "capacity":
            parent.state["previous"]["at"] = 2
        elif changed == "task":
            parent.state["ready"]["eng"] = []
        else:
            parent.state[changed] = "changed"
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    message = (
        "quota placement authority changed"
        if changed in {"config", "panic"}
        else "quota inputs changed while computing"
    )
    with pytest.raises(RevisionConflict, match=f"^{message}$"):
        quota_path.refresh("quota", "same", parent.store, None, parent.runtime, 1000, Deadline.after(10))

    assert not {"accept", "apply", "notices"}.intersection(parent.events)
    parent.runtime.quota_capacity.assert_not_called()


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("error", [cpu_worker.WorkerTimeout, cpu_worker.WorkerError, cpu_worker.Oversize])
def test_failed_quota_worker_has_no_inline_fallback_or_parent_writes(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    monkeypatch.setattr(cpu_worker.WORKER, "run", Mock(side_effect=error("failed")))
    with pytest.raises(error):
        quota_path.refresh("quota", "same", parent.store, None, parent.runtime, 1000, Deadline.after(10))

    assert parent.events == ["gather"]
    parent.runtime.quota_capacity.assert_not_called()


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_closed_parent_pass_rejects_an_early_worker_reply(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cpu_worker.WORKER, "run", Mock(return_value=SimpleNamespace(value={}, pid=1, cpu_s=0.1)))
    monkeypatch.setattr(timing, "keep", Mock(side_effect=TimeoutError("pass closed")))
    with pytest.raises(TimeoutError, match="pass closed"):
        quota_path.refresh("quota", "same", parent.store, None, parent.runtime, 1000, Deadline.after(10))

    assert not {"accept", "apply", "notices"}.intersection(parent.events)


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("stage", ["snapshot", "application"])
def test_quota_deadline_rejects_before_parent_effects(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    deadline = Deadline.after(10, clock=lambda: parent.state["clock"])

    def run(*args: Any) -> Any:
        parent.state["clock"] = 10.0
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    worker = Mock(side_effect=run)
    monkeypatch.setattr(cpu_worker.WORKER, "run", worker)
    if stage == "snapshot":
        parent.state["clock"] = 10.0

    with pytest.raises(cpu_worker.Expired, match=f"^quota {stage} deadline ended$"):
        quota_path.refresh("quota", "same", parent.store, None, parent.runtime, 1000, deadline)

    assert parent.events == ([] if stage == "snapshot" else ["gather"])
    if stage == "snapshot":
        worker.assert_not_called()
    else:
        worker.assert_called_once_with(quota_compute.JOB, parent.state["numeric"], deadline)


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_host_description_changes_keep_fresh_numeric_capacity(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(*args: Any) -> Any:
        parent.state["details"]["host"]["reason"] = "memory sample changed without changing room"
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    actions = quota_path.refresh("quota", "same", parent.store, None, parent.runtime, 1000, Deadline.after(10))

    assert actions == ["capacity changed", "quota warning"]
    assert parent.events[-3:] == ["accept", "apply", "notices"]


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_actual_quota_refresh_frees_expert_and_applies_before_dispatch(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    registered = {step.name: step for wave in registry.waves() for step in wave}
    quota, expert, dispatch = (registered[name] for name in ("quota notice", "expert seats", "dispatch seat"))
    computing, placed = Event(), Event()
    order: list[str] = []

    def worker(job: str, payload: Any, deadline: Deadline) -> Any:
        assert not getattr(parent.lock, "_is_owned")()
        computing.set()
        assert placed.wait(10.0)
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    def refresh(ctx: Context) -> Result:
        getattr(quota_notice, "refresh")("quota", "same", parent.store, None, parent.runtime, 1000, ctx.deadline)
        order.append("quota applied")
        return Result()

    def seats(ctx: Context) -> Result:
        assert computing.wait(10.0)
        with parent.lock:
            order.append("expert placed")
            placed.set()
        return Result()

    def dispatches(ctx: Context) -> Result:
        with parent.lock:
            assert "apply" in parent.events
            order.append("dispatched")
        return Result()

    monkeypatch.setattr(cpu_worker.WORKER, "run", worker)
    monkeypatch.setitem(quota.__dict__, "run", refresh)
    monkeypatch.setitem(expert.__dict__, "run", seats)
    monkeypatch.setitem(dispatch.__dict__, "run", dispatches)
    with pool.running(workers=3, critical_s=30.0, slow_s=30.0):
        records = engine.run_graph((quota, expert, dispatch), Context(View(), Deadline.after(30.0)))

    assert order == ["expert placed", "quota applied", "dispatched"]
    assert parent.events[-3:] == ["accept", "apply", "notices"]
    assert {row.name: row.outcome for row in records} == dict.fromkeys(
        ("quota notice", "expert seats", "dispatch seat"), engine.OK
    )
