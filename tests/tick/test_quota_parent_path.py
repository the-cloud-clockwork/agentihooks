import copy
import json
import os
from contextlib import nullcontext
from threading import Event, Lock
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import capacity, quota_notice, tick, timing
from scripts.tick import cpu_worker, quota_compute, quota_path
from scripts.tick.deadline import Deadline


@pytest.fixture
def parent(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    lock = Lock()
    ledger = object()
    state: dict[str, Any] = {
        "numeric": {"quota": 80, "reservation": 1, "account": "pool"},
        "details": {"host": {"room": 2}, "held": {}},
        "rows": {"one": {"id": "one", "done": False}},
        "ready": {"eng": [{"id": "one"}]},
        "previous": {"at": 1},
        "config": "same",
        "panic": None,
        "clock": 0.0,
    }
    events: list[str] = []

    def gathered(*args: Any) -> dict[str, Any]:
        assert args == ("quota", "same", store, ledger, runtime, 1000)
        assert not lock.locked()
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
        assert not lock.locked()
        return copy.deepcopy(state["numeric"]), copy.deepcopy(state["details"])

    def accept(decision: Any, details: Any) -> Any:
        assert decision == {"capacity": 2}
        assert details == state["details"]
        assert lock.locked()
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
        assert lock.locked()
        events.append("apply")
        return ["capacity changed"]

    def notices(*args: Any) -> list[str]:
        assert args == ("quota", store, 1000)
        assert lock.locked()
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

    store = SimpleNamespace(config=configured, agents=lambda slug: [])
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
def test_quota_reads_once_and_applies_under_the_parent_lock_after_an_unlocked_worker_wait(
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
        assert not parent.lock.locked()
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
    assert parent.events == ["gather", "compute", "accept", "apply", "notices"]
    assert record == {"worker_pid": parent.controller + 1, "worker_cpu_s": 0.1}
    assert [each.args[0] for each in measured.call_args_list] == ["quota prepare", "quota accounts", "quota worker"]
    kept.assert_called_once_with()
    parent.runtime.quota_capacity.assert_not_called()


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_legacy_quota_runtime_forwards_parent_calls_under_lock(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy = SimpleNamespace()
    worker = Mock(side_effect=AssertionError("legacy runtime has no worker snapshot"))

    def apply(*args: Any) -> list[str]:
        assert parent.lock.locked()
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


@pytest.mark.feature("quota-single-bounded-reading")
def test_a_bounded_quota_read_with_an_ended_deadline_reads_nothing(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seated = Mock(side_effect=AssertionError("read seats after the deadline"))
    monkeypatch.setattr(quota_path, "seated", seated)
    deadline = Deadline(0.0, clock=lambda: 0.0)

    with pytest.raises(cpu_worker.Expired, match="^quota snapshot deadline ended$"):
        quota_path.gather_by(deadline, "quota", "same", parent.store, parent.ledger, parent.runtime, 1000)

    seated.assert_not_called()
    assert parent.events == []
    assert not parent.lock.locked()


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


CODEX_READING = capacity.Account(
    "codex", "nestorcolt_gmail_personal", "OPEN", 0, 80.0, 60.0, cap=3, observed_at=1797888969.315
)
