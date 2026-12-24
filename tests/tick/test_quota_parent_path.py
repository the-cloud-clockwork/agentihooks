import copy
import json
import os
from contextlib import nullcontext
from dataclasses import replace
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
    ledger = object()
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
        assert args == ("quota", "same", store, ledger, runtime, 1000)
        assert getattr(lock, "_is_owned")() is ("gather" in events)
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
        assert getattr(lock, "_is_owned")() is (events.count("gather") == 2)
        return copy.deepcopy(state["numeric"]), copy.deepcopy(state["details"])

    def accept(decision: Any, details: Any) -> Any:
        assert decision == {"capacity": 2}
        assert details == state["details"]
        assert getattr(lock, "_is_owned")()
        events.append("accept")
        return decision

    def applied(*args: Any) -> list[str]:
        assert args[:6] == ("quota", "same", store, ledger, runtime, 1000)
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
    return SimpleNamespace(
        state=state, events=events, store=store, runtime=runtime, lock=lock, controller=controller, ledger=ledger
    )


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("active_panic", [False, True])
def test_fresh_quota_applies_under_parent_lock_after_unlocked_worker_wait(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, active_panic: bool
) -> None:
    parent.state["panic"] = tick.panic.Panic(1, "quota repair", False, ()) if active_panic else None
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
    actions = getattr(quota_notice, "refresh")(
        "quota", "same", parent.store, parent.ledger, parent.runtime, 1000, budget
    )

    assert actions == ["capacity changed", "quota warning"]
    assert parent.events == ["gather", "compute", "gather", "accept", "apply", "notices"]
    assert record == {"worker_pid": parent.controller + 1, "worker_cpu_s": 0.1}
    snapshot = ["quota prepare", "quota accounts"]
    assert [each.args[0] for each in measured.call_args_list] == [*snapshot, "quota worker", *snapshot]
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
        assert args == ("quota", "same", parent.store, parent.ledger, legacy, 1000)
        return ["legacy capacity"]

    monkeypatch.setattr(capacity, "apply", apply)
    monkeypatch.setattr(cpu_worker.WORKER, "run", worker)

    actions = quota_path.refresh("quota", "same", parent.store, parent.ledger, legacy, 1000, Deadline.after(10))

    assert actions == ["legacy capacity", "quota warning"]
    assert parent.events == ["notices"]
    worker.assert_not_called()


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_legacy_quota_runtime_with_an_ended_deadline_applies_nothing(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply = Mock(side_effect=AssertionError("applied after the deadline"))
    monkeypatch.setattr(capacity, "apply", apply)
    deadline = Deadline(0.0, clock=lambda: 0.0)

    with pytest.raises(cpu_worker.Expired, match="^quota snapshot deadline ended$"):
        quota_path.refresh("quota", "same", parent.store, parent.ledger, SimpleNamespace(), 1000, deadline)

    apply.assert_not_called()
    assert parent.events == []


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("changed", ["quota", "reservation", "account", "config", "panic"])
@pytest.mark.parametrize("active_panic", [False, True])
def test_changed_quota_authority_discards_reply_without_parent_application(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, changed: str, active_panic: bool
) -> None:
    parent.state["panic"] = tick.panic.Panic(1, "quota repair", False, ()) if active_panic else None

    def run(*args: Any) -> Any:
        if changed in {"quota", "reservation", "account"}:
            parent.state["numeric"][changed] = "changed"
        elif changed == "panic":
            parent.state["panic"] = None if active_panic else tick.panic.Panic(1, "quota repair", False, ())
        else:
            parent.state[changed] = "changed"
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    path = f"numeric.{changed}"
    message = (
        "quota placement authority changed"
        if changed in {"config", "panic"}
        else f"quota inputs changed while computing: {path}"
    )
    with pytest.raises(RevisionConflict, match=f"^{message}$"):
        quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(10))

    assert not {"accept", "apply", "notices"}.intersection(parent.events)
    parent.runtime.quota_capacity.assert_not_called()


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize("changed", ["previous_decision", "ready_lane"])
@pytest.mark.parametrize("active_panic", [False, True])
def test_unrelated_prepared_churn_keeps_fresh_quota_application(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, changed: str, active_panic: bool
) -> None:
    parent.state["panic"] = tick.panic.Panic(1, "quota repair", False, ()) if active_panic else None

    def run(*args: Any) -> Any:
        if changed == "previous_decision":
            parent.state["previous"]["at"] = 2
        else:
            parent.state["ready"]["eng"] = []
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    actions = quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(10))

    assert actions == ["capacity changed", "quota warning"]
    assert parent.events[-3:] == ["accept", "apply", "notices"]


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("error", [cpu_worker.WorkerTimeout, cpu_worker.WorkerError, cpu_worker.Oversize])
def test_failed_quota_worker_has_no_inline_fallback_or_parent_writes(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    monkeypatch.setattr(cpu_worker.WORKER, "run", Mock(side_effect=error("failed")))
    with pytest.raises(error):
        quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(10))

    assert parent.events == ["gather"]
    parent.runtime.quota_capacity.assert_not_called()


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_closed_parent_pass_rejects_an_early_worker_reply(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cpu_worker.WORKER, "run", Mock(return_value=SimpleNamespace(value={}, pid=1, cpu_s=0.1)))
    monkeypatch.setattr(timing, "keep", Mock(side_effect=TimeoutError("pass closed")))
    with pytest.raises(TimeoutError, match="pass closed"):
        quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(10))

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
        quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, deadline)

    assert parent.events == ([] if stage == "snapshot" else ["gather"])
    if stage == "snapshot":
        worker.assert_not_called()
    else:
        worker.assert_called_once_with(quota_compute.JOB, parent.state["numeric"], deadline)


@pytest.mark.feature("quota-step-failure-keeps-the-pass")
def test_a_deadline_that_ends_in_the_second_snapshot_expires_the_step_and_writes_nothing(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    deadline = Deadline.after(10, clock=lambda: parent.state["clock"])
    read = quota_path.gather

    def slow(*args: Any) -> dict[str, Any]:
        found = read(*args)
        if parent.events.count("gather") == 2:
            parent.state["clock"] = 10.0
        return found

    monkeypatch.setattr(quota_path, "gather", slow)
    monkeypatch.setattr(
        cpu_worker.WORKER, "run", Mock(return_value=SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1))
    )

    with pytest.raises(cpu_worker.Expired, match="^quota application deadline ended$"):
        quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, deadline)

    assert parent.events == ["gather", "gather"]
    parent.runtime.quota_capacity.assert_not_called()


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_host_description_changes_keep_fresh_numeric_capacity(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(*args: Any) -> Any:
        parent.state["details"]["host"]["reason"] = "memory sample changed without changing room"
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    actions = quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(10))

    assert actions == ["capacity changed", "quota warning"]
    assert parent.events[-3:] == ["accept", "apply", "notices"]


@pytest.mark.feature("quota-recheck-decision-inputs-only")
def test_host_room_limit_held_changes_keep_fresh_numeric_capacity(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent.state["details"]["autoscale"] = {"eng": 2, "host": {"room": 2, "limit": "", "held": False}}

    def run(*args: Any) -> Any:
        parent.state["details"]["host"] = {"room": 0, "limit": "memory", "held": True}
        parent.state["details"]["autoscale"]["host"] = {"room": 0, "limit": "memory", "held": True}
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    actions = quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(10))

    assert actions == ["capacity changed", "quota warning"]
    assert parent.events[-3:] == ["accept", "apply", "notices"]


@pytest.mark.feature("quota-recheck-decision-inputs-only")
def test_autoscale_reason_text_changes_keep_fresh_numeric_capacity(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent.state["details"]["autoscale"] = {
        "eng": 2,
        "reason": "Quota seats 0 (claude 0, codex 0); host room 25; ceiling 0 of 0.",
    }

    def run(*args: Any) -> Any:
        parent.state["details"]["autoscale"]["reason"] = (
            "Quota seats 0 (claude 0, codex 0); host room 26; ceiling 0 of 0."
        )
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    actions = quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(10))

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
        getattr(quota_notice, "refresh")(
            "quota", "same", parent.store, parent.ledger, parent.runtime, 1000, ctx.deadline
        )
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


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_quota_authority_reads_sorted_reservation_and_placement_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import dispatcher, preempt

    prepared = {"agents": [], "demand": {}, "requirements": {}}
    numeric = {"capacity": 2}
    details = {"host": {"room": 2}, "held": {}}
    redis = SimpleNamespace(
        smembers=Mock(return_value={"second", "first"}),
        mget=Mock(return_value=[1000, "eng", 2000, "ci"]),
        get=Mock(return_value="placement generation"),
    )
    store = SimpleNamespace(redis=redis, key=lambda *parts: ":".join(parts))
    runtime = SimpleNamespace(quota_snapshot=Mock(return_value=(numeric, details)))
    ledger = object()
    prepare = Mock(return_value=prepared)
    monkeypatch.setattr(capacity, "prepare", prepare)

    found = quota_path.gather("quota", "config", store, ledger, runtime, 1000)

    prepare.assert_called_once_with("quota", "config", store, ledger, runtime, 1000)
    runtime.quota_snapshot.assert_called_once_with("config", [], 1.0, {}, {})
    redis.smembers.assert_called_once_with(store.key("quota", preempt.WAITING))
    redis.mget.assert_called_once_with(
        [store.key("quota", field, task) for task in ("first", "second") for field in (preempt.EPISODE, preempt.LANE)]
    )
    redis.get.assert_called_once_with(store.key("quota", dispatcher.HEAD))
    assert found == {
        "prepared": prepared,
        "numeric": numeric,
        "details": details,
        "heads": "placement generation",
        "reservations": [["first", "second"], [1000, "eng", 2000, "ci"]],
    }


@pytest.mark.feature("swarm-tick-store-calls")
def test_a_quota_snapshot_times_its_prepared_half_apart_from_its_accounts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    redis = SimpleNamespace(smembers=Mock(return_value=set()), get=Mock(return_value=None))
    store = SimpleNamespace(redis=redis, key=lambda *parts: ":".join(parts))
    runtime = SimpleNamespace(quota_snapshot=Mock(return_value=({}, {})))
    monkeypatch.setattr(capacity, "prepare", Mock(return_value={"agents": [], "demand": {}, "requirements": {}}))

    with timing.tick("quota"):
        quota_path.gather("quota", "config", store, object(), runtime, 1000)

    rows = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [row["step"] for row in rows if row["phase"] == "finished"] == ["quota prepare", "quota accounts"]


@pytest.mark.feature("quota-rows-beside-prepare")
def test_a_quota_snapshot_reads_its_account_rows_while_the_ready_work_is_prepared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked, prepared = Event(), Event()
    rows = [CODEX_READING]

    def read(now: float) -> list[capacity.Account]:
        asked.set()
        assert prepared.wait(10.0)
        return rows

    def prepare(*args: Any) -> dict[str, Any]:
        assert asked.wait(10.0)
        prepared.set()
        return {"agents": ["agent"], "demand": {"eng": 1}, "requirements": {}}

    redis = SimpleNamespace(smembers=Mock(return_value=set()), get=Mock(return_value=None))
    store = SimpleNamespace(redis=redis, key=lambda *parts: ":".join(parts))
    snapshot = Mock(return_value=({"seats": 1}, {}))
    runtime = SimpleNamespace(quota_rows=Mock(side_effect=read), quota_snapshot=snapshot)
    monkeypatch.setattr(capacity, "prepare", prepare)

    found = quota_path.gather("quota", "config", store, object(), runtime, 1000)

    assert found["numeric"] == {"seats": 1}
    runtime.quota_rows.assert_called_once_with(1.0)
    snapshot.assert_called_once_with("config", ["agent"], 1.0, {"eng": 1}, {}, rows=rows)


@pytest.mark.feature("quota-rows-beside-prepare")
def test_a_failed_account_read_fails_the_quota_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = SimpleNamespace(quota_rows=Mock(side_effect=OSError("no answer")), quota_snapshot=Mock())
    monkeypatch.setattr(capacity, "prepare", Mock(return_value={"agents": [], "demand": {}, "requirements": {}}))

    with pytest.raises(OSError, match="no answer"):
        quota_path.gather("quota", "config", SimpleNamespace(), object(), runtime, 1000)

    runtime.quota_snapshot.assert_not_called()


@pytest.mark.feature("quota-recheck-decision-inputs-only")
def test_autoscale_authority_ignores_only_host_description() -> None:
    found = {
        "prepared": {"rows": {"one": {"id": "one", "done": True}}, "agents": [{"id": "a"}]},
        "numeric": {"capacity": 2},
        "details": {
            "host": {"room": 2, "reason": "first sample"},
            "autoscale": {
                "eng": 2,
                "reason": "host room 2; ceiling 2 of 2.",
                "host": {"room": 2, "reason": "second sample"},
            },
        },
        "heads": "generation-1",
        "reservations": [["one"], ["eng"]],
    }
    original = copy.deepcopy(found)

    authority = quota_path.snapshot_authority(found)

    assert found == original
    assert authority == {
        "numeric": {"capacity": 2},
        "details": {"autoscale": {"eng": 2}},
        "heads": "generation-1",
        "reservations": [["one"], ["eng"]],
    }
    assert "host" not in authority["details"]
    assert "host" not in authority["details"]["autoscale"]
    assert "reason" not in authority["details"]["autoscale"]
    assert "prepared" not in authority


CODEX_READING = capacity.Account(
    "codex", "nestorcolt_gmail_personal", "OPEN", 0, 80.0, 60.0, cap=3, observed_at=1797888969.315
)


@pytest.mark.feature("quota-recheck-decision-inputs-only")
def test_refreshed_reading_time_applies_the_reply_with_the_fresh_reading_time(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent.state["numeric"]["observations"] = [capacity.record(CODEX_READING)]
    refreshed = capacity.record(replace(CODEX_READING, observed_at=1797888981.414))
    accepted: list[Any] = []
    applied: list[Any] = []

    def run(*args: Any) -> Any:
        parent.state["numeric"]["observations"] = [copy.deepcopy(refreshed)]
        return SimpleNamespace(value={"capacity": 2, "accounts": [capacity.record(CODEX_READING)]}, pid=1, cpu_s=0.1)

    def accept(decision: Any, details: Any) -> Any:
        accepted.append(copy.deepcopy(decision))
        return decision

    def apply(*args: Any) -> list[str]:
        applied.append(args[6]["decision"])
        return ["capacity changed"]

    monkeypatch.setattr(parent.runtime, "quota_accept", accept)
    monkeypatch.setattr(capacity, "apply", apply)
    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    actions = quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(10))

    assert actions == ["capacity changed", "quota warning"]
    assert accepted == [{"capacity": 2, "accounts": [refreshed]}]
    assert applied == [{"capacity": 2, "accounts": [refreshed]}]


@pytest.mark.feature("quota-recheck-decision-inputs-only")
def test_pending_raise_moved_by_an_admission_applies_the_fresh_pending_raise(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent.state["details"]["autoscale"] = {
        "ceilings": {"eng": 2, "ci": 1, "plan": 0},
        "pending_raise": {"target": 33, "ticks": 1, "since": 900},
    }

    def run(*args: Any) -> Any:
        parent.state["details"]["autoscale"]["pending_raise"] = {"target": 32, "ticks": 1, "since": 900}
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    stored: list[Any] = []
    checked = parent.runtime.quota_accept

    def accept(decision: Any, details: Any) -> Any:
        stored.append(copy.deepcopy(details["autoscale"]["pending_raise"]))
        return checked(decision, details)

    monkeypatch.setattr(parent.runtime, "quota_accept", accept)
    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    actions = quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(10))

    assert actions == ["capacity changed", "quota warning"]
    assert parent.events[-3:] == ["accept", "apply", "notices"]
    assert stored == [{"target": 32, "ticks": 1, "since": 900}]


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize("changed", ["sessions", "week_left", "ceilings"])
def test_quota_authority_ignores_reading_time_and_pending_raise_but_not_real_changes(changed: str) -> None:
    def found(reading: capacity.Account, ceilings: int, target: int) -> dict[str, Any]:
        return {
            "numeric": {"observations": [capacity.record(reading)]},
            "details": {
                "host": {"room": 2},
                "autoscale": {"ceilings": {"eng": ceilings}, "pending_raise": {"target": target, "ticks": 1}},
            },
            "heads": "generation-1",
            "reservations": [],
        }

    first = found(CODEX_READING, 2, 33)
    later = replace(CODEX_READING, observed_at=1797888981.414)
    assert quota_path.snapshot_authority(found(later, 2, 32)) == quota_path.snapshot_authority(first)

    if changed == "sessions":
        moved = found(replace(later, sessions=1), 2, 32)
    elif changed == "week_left":
        moved = found(replace(later, week_left=40.0), 2, 32)
    else:
        moved = found(later, 3, 32)
    assert quota_path.snapshot_authority(moved) != quota_path.snapshot_authority(first)


@pytest.mark.feature("quota-recheck-decision-inputs-only")
def test_a_quota_conflict_names_every_changed_input_and_an_equal_snapshot_none(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = replace(CODEX_READING, harness="claude", name="other", state="CLOSED", cap=None)
    first: dict[str, Any] = {
        "observations": [capacity.record(CODEX_READING), capacity.record(other)],
        "seats": [{"harness": "codex", "account": "gone", "sessions": 0}],
        "requirements": {"eng": [["claude"], ["codex"]]},
        "warned": [["claude", "a", "week"], ["codex", "b", "week"]],
        "busy": {"eng": 1, "ci": 0},
    }
    second = copy.deepcopy(first)
    second["observations"] = [
        capacity.record(replace(other, state="OPEN", cap=2)),
        capacity.record(replace(CODEX_READING, sessions=1, week_left=59.0)),
    ]
    second["seats"] = []
    second["requirements"]["eng"][1] = ["secret text"]
    second["warned"].reverse()
    second["busy"]["ci"] = 2
    parent.state["numeric"] = first

    assert quota_path.differing(first, copy.deepcopy(first)) == []
    assert quota_path.differing([first["busy"]], [second["busy"], 3]) == ["0.ci 0 to 2", "1 added"]
    assert quota_path.differing(
        {"observations": first["observations"]}, {"observations": first["observations"][::-1]}
    ) == ["observations order"]
    twice = [{"harness": "codex", "account": "same", "sessions": sessions} for sessions in (0, 5)]
    moved = [{**twice[0], "sessions": 1}, twice[1]]
    assert quota_path.differing({"seats": twice}, {"seats": moved}) == ["seats.0.sessions 0 to 1"]

    def run(*args: Any) -> Any:
        parent.state["numeric"] = second
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    with pytest.raises(RevisionConflict) as conflict:
        quota_path.refresh("quota", "same", parent.store, parent.ledger, parent.runtime, 1000, Deadline.after(10))

    assert str(conflict.value) == "quota inputs changed while computing: " + "; ".join(
        [
            "numeric.busy.ci 0 to 2",
            "numeric.observations.claude other.cap None to 2",
            "numeric.observations.claude other.state",
            "numeric.observations.codex nestorcolt_gmail_personal.sessions 0 to 1",
            "numeric.observations.codex nestorcolt_gmail_personal.week_left 60 to 59",
            "numeric.requirements.eng.1.0",
            "numeric.seats.codex gone removed",
            "numeric.warned.0.0",
            "numeric.warned.0.1",
            "numeric.warned.1.0",
            "numeric.warned.1.1",
        ]
    )
    assert "apply" not in parent.events
