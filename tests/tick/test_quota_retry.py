import copy
from threading import RLock
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import capacity, quota_notice, tick
from scripts.tick import cpu_worker, quota_path
from scripts.tick.deadline import Deadline
from scripts.tick.ports.records import RevisionConflict


@pytest.fixture
def retry_parent(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    lock = RLock()
    snapshot: dict[str, Any] = {
        "numeric": {
            "observations": [{"harness": "codex", "name": "pool", "state": "OPEN", "week_left": 73.0}],
            "demand": {"eng": 1},
        },
        "details": {"autoscale": {"ceilings": {"eng": 2}}},
        "heads": "same",
        "reservations": [["one", "two", "three"], [1000, "eng", 1000, "eng", 1000, "ci"]],
        "prepared": {},
    }
    state: dict[str, Any] = {"config": "same", "panic": None, "clock": 0.0}
    gathers: list[dict[str, Any]] = []

    def gather(*args: Any) -> dict[str, Any]:
        assert getattr(lock, "_is_owned")() is bool(gathers)
        gathers.append(copy.deepcopy(snapshot))
        return copy.deepcopy(snapshot)

    store = SimpleNamespace(config=lambda slug: state["config"])
    runtime = SimpleNamespace(quota_snapshot=Mock(), quota_accept=Mock(side_effect=lambda value, details: value))
    applied = Mock(return_value=["applied"])
    notices = Mock(return_value=["notice"])
    monkeypatch.setattr(tick, "PLACING", lock)
    monkeypatch.setattr(tick.panic, "state", lambda store, slug: state["panic"])
    monkeypatch.setattr(quota_path, "gather", gather)
    monkeypatch.setattr(capacity, "apply", applied)
    monkeypatch.setattr(quota_notice, "notices", notices)
    return SimpleNamespace(
        snapshot=snapshot,
        state=state,
        gathers=gathers,
        store=store,
        runtime=runtime,
        applied=applied,
        notices=notices,
        lock=lock,
        deadline=Deadline(10.0, lambda: state["clock"]),
    )


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize("field", ["five_left", "week_left"])
@pytest.mark.parametrize(
    "before,after", [(43.00000000000001, 43.0), (42.5, 43.0), (0.49999999999999994, 0.0), (None, None)]
)
def test_quota_authority_uses_page_whole_percent_without_mutation(
    retry_parent: SimpleNamespace, field: str, before: float | None, after: float | None
) -> None:
    first = retry_parent.snapshot
    first["numeric"]["observations"][0][field] = before
    second = copy.deepcopy(first)
    second["numeric"]["observations"][0][field] = after
    original = copy.deepcopy(first)
    assert quota_path.snapshot_authority(first) == quota_path.snapshot_authority(second)
    assert first == original


@pytest.mark.feature("quota-recheck-decision-inputs-only")
def test_rounding_only_quota_drift_applies_without_second_computation(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = retry_parent
    parent.snapshot["numeric"]["observations"][0]["week_left"] = 43.00000000000001

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        parent.snapshot["numeric"]["observations"][0]["week_left"] = 43.0
        return SimpleNamespace(value={"attempt": 1}, pid=1, cpu_s=0.1)

    worker = Mock(side_effect=run)
    monkeypatch.setattr(cpu_worker.WORKER, "run", worker)
    assert quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, parent.deadline) == [
        "applied",
        "notice",
    ]
    assert worker.call_count == 1
    parent.applied.assert_called_once()


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize("changed", ["demand", "ceilings", "week_left", "sessions", "reservations", "shared", "heads"])
def test_changed_quota_inputs_recompute_once_from_fresh_snapshot(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    parent = retry_parent
    calls: list[dict[str, Any]] = []

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        assert not getattr(parent.lock, "_is_owned")()
        assert deadline is parent.deadline
        calls.append(copy.deepcopy(numeric))
        if len(calls) == 1:
            if changed == "demand":
                parent.snapshot["numeric"]["demand"]["eng"] = 2
            elif changed == "ceilings":
                parent.snapshot["details"]["autoscale"]["ceilings"]["eng"] = 3
            elif changed == "reservations":
                parent.snapshot["reservations"][0][2] = "four"
            elif changed == "shared":
                parent.snapshot["numeric"]["shared"] = {"claude": 7}
            elif changed == "heads":
                parent.snapshot["heads"] = "fresh"
            else:
                parent.snapshot["numeric"]["observations"][0][changed] = 72.0 if changed == "week_left" else 1
        return SimpleNamespace(value={"attempt": len(calls)}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, parent.deadline)
    assert len(calls) == 2
    assert calls[1] == parent.snapshot["numeric"]
    assert len(parent.gathers) == 3
    parent.applied.assert_called_once()
    assert parent.applied.call_args.args[6]["decision"] == {"attempt": 2}


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("changed", ["state", "config", "panic"])
@pytest.mark.parametrize("attempt", [1, 2])
def test_changed_protected_authority_stops_quota_apply_even_on_retry(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, changed: str, attempt: int
) -> None:
    parent = retry_parent
    calls = 0

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        nonlocal calls
        calls += 1
        parent.snapshot["numeric"]["demand"]["eng"] += 1
        if calls == attempt:
            if changed == "state":
                parent.snapshot["numeric"]["observations"][0]["state"] = "CLOSED"
            elif changed in {"config", "panic"}:
                parent.state[changed] = "changed"
            else:
                parent.snapshot[changed] = "changed"
        return SimpleNamespace(value={"attempt": calls}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    with pytest.raises(RevisionConflict):
        quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, parent.deadline)
    assert calls == attempt
    parent.runtime.quota_accept.assert_not_called()
    parent.applied.assert_not_called()
    parent.notices.assert_not_called()


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("expired_at", [1, 2])
def test_quota_retry_keeps_original_deadline_before_any_parent_effect(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, expired_at: int
) -> None:
    parent = retry_parent
    calls = 0

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        nonlocal calls
        calls += 1
        assert deadline is parent.deadline
        parent.snapshot["numeric"]["demand"]["eng"] += 1
        if calls == expired_at:
            parent.state["clock"] = 10.0
        return SimpleNamespace(value={}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    with pytest.raises(cpu_worker.Expired):
        quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, parent.deadline)
    assert calls == expired_at
    parent.runtime.quota_accept.assert_not_called()
    parent.applied.assert_not_called()
    parent.notices.assert_not_called()


@pytest.mark.feature("quota-recheck-decision-inputs-only")
def test_quota_inputs_changing_again_do_not_start_a_third_computation(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = retry_parent
    calls = 0

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        nonlocal calls
        calls += 1
        parent.snapshot["numeric"]["demand"]["eng"] += 1
        return SimpleNamespace(value={}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    with pytest.raises(RevisionConflict, match="quota inputs changed while computing"):
        quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, parent.deadline)
    assert calls == 2
    parent.runtime.quota_accept.assert_not_called()
    parent.applied.assert_not_called()
    parent.notices.assert_not_called()
