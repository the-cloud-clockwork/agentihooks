import copy
import os
from threading import RLock
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import capacity, quota_notice, tick, timing
from scripts.tick import cpu_worker, quota_path
from scripts.tick.deadline import Deadline
from scripts.tick.ports.records import RevisionConflict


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
        assert getattr(lock, "_is_owned")()
        return copy.deepcopy(state["numeric"]), copy.deepcopy(state["details"])

    def accept(decision: Any, details: Any) -> Any:
        assert getattr(lock, "_is_owned")()
        events.append("accept")
        return decision

    def applied(*args: Any) -> list[str]:
        assert getattr(lock, "_is_owned")()
        events.append("apply")
        return ["capacity changed"]

    def notices(*args: Any) -> list[str]:
        assert getattr(lock, "_is_owned")()
        assert os.getpid() == controller
        events.append("notices")
        return ["quota warning"]

    controller = os.getpid()
    monkeypatch.setattr(tick, "PLACING", lock)
    monkeypatch.setattr(tick.panic, "state", lambda *args: state["panic"])
    monkeypatch.setattr(capacity, "prepare", gathered)
    monkeypatch.setattr(capacity, "apply", applied)
    monkeypatch.setattr(quota_notice, "notices", notices)
    store = SimpleNamespace(
        config=lambda slug: state["config"],
        key=lambda *args: "heads",
        redis=SimpleNamespace(get=lambda key: state["heads"]),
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
    def run(job: str, payload: Any, deadline: Deadline) -> Any:
        assert not getattr(parent.lock, "_is_owned")()
        assert payload == parent.state["numeric"]
        assert "environment" not in payload
        parent.events.append("compute")
        return SimpleNamespace(value={"capacity": 2}, pid=parent.controller + 1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    actions = getattr(quota_notice, "refresh")(
        "quota", "same", parent.store, None, parent.runtime, 1000, Deadline.after(10)
    )

    assert actions == ["capacity changed", "quota warning"]
    assert parent.events == ["gather", "compute", "gather", "accept", "apply", "notices"]
    parent.runtime.quota_capacity.assert_not_called()


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_changed_host_diagnostics_keep_the_same_numeric_quota_authority(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(*args: Any) -> Any:
        parent.state["details"]["host"]["reason"] = "new load and memory sample"
        parent.state["details"]["autoscale"] = {"host": {"reason": "new diagnostic"}}
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    assert quota_path.refresh("quota", "same", parent.store, None, parent.runtime, 1000, Deadline.after(10)) == [
        "capacity changed",
        "quota warning",
    ]
    assert parent.events[-3:] == ["accept", "apply", "notices"]


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize(
    "changed", ["quota", "reservation", "account", "heads", "capacity", "task", "config", "panic", "host"]
)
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
        elif changed == "host":
            parent.state["details"]["host"]["room"] = 1
        else:
            parent.state[changed] = "changed"
        return SimpleNamespace(value={"capacity": 2}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    with pytest.raises(RevisionConflict):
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
