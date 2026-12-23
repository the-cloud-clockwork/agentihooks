import copy
from threading import RLock
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.routing import reservation
from scripts.swarm import capacity, quota_handoff, quota_notice, tick
from scripts.swarm.store import SwarmConfig
from scripts.tick import cpu_worker, quota_compute, quota_path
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


def reset_rows(week: int, five: int) -> dict[str, Any]:
    reading = capacity.Account("codex", "pool", "OPEN", 0, 80.0, 60.0, week_resets_at=week, five_resets_at=five)
    return {
        "observations": [capacity.record(reading)],
        "seats": [{"harness": "codex", "account": "pool", "sessions": 0, "spend_before": week}],
    }


def refresh_with_moved_reset(
    parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, before: int, after: int
) -> list[dict[str, Any]]:
    parent.snapshot["numeric"].update(reset_rows(before, before))
    calls: list[dict[str, Any]] = []

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        calls.append(copy.deepcopy(numeric))
        parent.snapshot["numeric"].update(reset_rows(after, after))
        value = {"attempt": len(calls), "accounts": numeric["observations"]}
        return SimpleNamespace(value=value, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    assert quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, parent.deadline) == [
        "applied",
        "notice",
    ]
    parent.applied.assert_called_once()
    assert parent.applied.call_args.args[6]["decision"] == {
        "attempt": len(calls),
        "accounts": reset_rows(after, after)["observations"],
    }
    return calls


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize("moved", [1, -1, 60])
def test_reset_time_jitter_applies_the_exact_fresh_time_without_second_computation(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, moved: int
) -> None:
    assert len(refresh_with_moved_reset(retry_parent, monkeypatch, 1798329613, 1798329613 + moved)) == 1


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize("before,after", [(1798329599, 1798329600), (1798329600, 1798329599)])
def test_reset_time_jitter_across_the_edge_of_a_minute_applies_without_second_computation(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, before: int, after: int
) -> None:
    assert before // 60 != after // 60
    assert len(refresh_with_moved_reset(retry_parent, monkeypatch, before, after)) == 1


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize("moved", [61, 7 * 24 * 3600])
def test_a_new_week_reset_computes_once_more_and_applies(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, moved: int
) -> None:
    calls = refresh_with_moved_reset(retry_parent, monkeypatch, 1798329613, 1798329613 + moved)
    assert len(calls) == 2
    assert calls[1] == retry_parent.snapshot["numeric"]


def refresh_with_changed_login(
    parent: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    before: tuple[str, int, int],
    after: tuple[str, int, int],
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def observe(state: str, week: int, five: int) -> None:
        rows = reset_rows(week, five)
        rows["observations"][0]["state"] = state
        parent.snapshot["numeric"].update(rows)

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        calls.append(copy.deepcopy(numeric))
        observe(*after)
        return SimpleNamespace(value={"attempt": len(calls)}, pid=1, cpu_s=0.1)

    observe(*before)
    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, parent.deadline)
    return calls


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize(
    "week,five",
    [(7 * 24 * 3600, 7 * 24 * 3600), (7 * 24 * 3600, 0), (0, 5 * 3600)],
    ids=["both windows move", "only the week moves", "only the five hours move"],
)
def test_a_closed_login_that_opens_with_a_moved_reset_time_computes_once_more_and_applies(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, week: int, five: int
) -> None:
    reset = 1798329613
    calls = refresh_with_changed_login(
        retry_parent, monkeypatch, ("CLOSED", reset, reset), ("OPEN", reset + week, reset + five)
    )
    assert len(calls) == 2
    assert calls[1] == retry_parent.snapshot["numeric"]
    retry_parent.applied.assert_called_once()
    assert retry_parent.applied.call_args.args[6]["decision"] == {"attempt": 2}


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize(
    "before,after,moved",
    [("CLOSED", "OPEN", 0), ("CLOSED", "OPEN", 60), ("OPEN", "CLOSED", 7 * 24 * 3600)],
    ids=["opens with the same reset time", "opens with a jittered reset time", "closes with a moved reset time"],
)
def test_a_login_that_closes_or_opens_without_a_moved_reset_time_stops_quota_apply(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, before: str, after: str, moved: int
) -> None:
    reset = 1798329613
    with pytest.raises(RevisionConflict, match="codex pool.state"):
        refresh_with_changed_login(
            retry_parent, monkeypatch, (before, reset, reset), (after, reset + moved, reset + moved)
        )
    retry_parent.applied.assert_not_called()


@pytest.mark.feature("quota-recheck-decision-inputs-only")
def test_a_missing_reset_time_and_a_seat_order_stay_changes_beside_a_jitter() -> None:
    def seats(first: int | None, second: int) -> dict[str, Any]:
        rows = (("one", first), ("two", second))
        return {"seats": [{"harness": "codex", "account": name, "spend_before": reset} for name, reset in rows]}

    found = seats(1798329613, 1798500000)
    jittered = seats(1798329614, 1798500001)
    assert quota_path.differing(found, jittered) == []
    assert quota_path.differing(found, {"seats": jittered["seats"][::-1]}) == ["seats order"]
    assert quota_path.differing(found, seats(None, 1798500000)) == ["seats.codex one.spend_before 1798329613 to None"]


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


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize("moved", [1, 7 * 24 * 3600])
@pytest.mark.parametrize("changed", ["state", "config", "panic"])
def test_changed_protected_authority_stops_quota_apply_beside_a_moved_reset_time(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, changed: str, moved: int
) -> None:
    parent = retry_parent
    parent.snapshot["numeric"].update(reset_rows(1798329613, 1798329613))
    calls = 0

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        nonlocal calls
        calls += 1
        parent.snapshot["numeric"].update(reset_rows(1798329613 + moved, 1798329613 + moved))
        if changed == "state":
            parent.snapshot["numeric"]["observations"][0]["state"] = "CLOSED"
        else:
            parent.state[changed] = "changed"
        return SimpleNamespace(value={}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    with pytest.raises(RevisionConflict):
        quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, parent.deadline)
    assert calls == 1
    parent.applied.assert_not_called()


def login_rows(held: str, reserved: bool, free: str = "OPEN") -> dict[str, Any]:
    rows = [
        capacity.Account("claude", name, state, 0, 80.0, 60.0, 0 if state == "CLOSED" else 3)
        for name, state in (("free", free), ("held", held))
    ]
    if reserved:
        rows = capacity.reserve(rows, reservation.SlotGate("claude", frozenset({"held"})))
    config = SwarmConfig("sw", "/", max_eng=2, max_ci=0, max_plan=0, max_review=0, lanes={"eng": {"agent": "claude"}})
    return quota_compute.snapshot(config, rows, [], {"eng": 2}, None, None, {})


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize(
    "before,after,places",
    [
        (("OPEN", False), ("OPEN", True), {"free"}),
        (("OPEN", True), ("OPEN", False), {"free", "held"}),
        (("CLOSED", False), ("CLOSED", True), {"free"}),
    ],
)
def test_a_reservation_that_appears_or_goes_computes_once_more_and_places_nobody_on_the_reserved_login(
    retry_parent: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    before: tuple[str, bool],
    after: tuple[str, bool],
    places: set[str],
) -> None:
    parent = retry_parent
    parent.snapshot["numeric"] = login_rows(*before)
    calls = 0

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        nonlocal calls
        calls += 1
        parent.snapshot["numeric"] = login_rows(*after)
        return SimpleNamespace(value=quota_compute.compute(copy.deepcopy(numeric)), pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, parent.deadline)
    assert calls == 2
    parent.applied.assert_called_once()
    placed = parent.applied.call_args.args[6]["decision"]["placements"]["eng"]
    assert len(placed) == 2
    assert {slot["account"] for slot in placed} == places


def waiting_handoff(numeric: dict[str, Any]) -> dict[str, str]:
    predecessor = ("claude", "free")
    rows = [capacity.Account(**row) for row in numeric["observations"]]

    def reason(row: capacity.Account) -> str:
        return quota_handoff.exclusion(row, quota_handoff.Thresholds(), predecessor)

    return {"task": quota_handoff.refusal(predecessor, ("claude",), rows, reason)} if all(map(reason, rows)) else {}


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize("reserved", [False, True])
def test_a_reservation_that_changes_why_a_quota_handoff_waits_computes_once_more(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, reserved: bool
) -> None:
    parent = retry_parent
    seen: list[dict[str, str]] = []

    def observe(taken: bool) -> None:
        parent.snapshot["numeric"] = login_rows("OPEN", taken)
        parent.snapshot["details"]["held"] = waiting_handoff(parent.snapshot["numeric"])
        seen.append(parent.snapshot["details"]["held"])

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        observe(reserved)
        return SimpleNamespace(value={"attempt": len(seen) - 1}, pid=1, cpu_s=0.1)

    observe(not reserved)
    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, parent.deadline)
    assert [bool(held) for held in seen] == [not reserved, reserved, reserved]
    parent.applied.assert_called_once()
    assert parent.applied.call_args.args[6]["decision"] == {"attempt": 2}
    assert parent.runtime.quota_accept.call_args.args[1]["held"] == seen[-1]


@pytest.mark.feature("quota-recheck-decision-inputs-only")
@pytest.mark.parametrize("reserved", [False, True])
def test_a_login_that_closes_stops_quota_apply_even_beside_another_login_being_reserved(
    retry_parent: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, reserved: bool
) -> None:
    parent = retry_parent
    parent.snapshot["numeric"] = login_rows("OPEN", False)

    def run(job: str, numeric: dict[str, Any], deadline: Deadline) -> SimpleNamespace:
        parent.snapshot["numeric"] = login_rows("OPEN", reserved, free="CLOSED")
        return SimpleNamespace(value={}, pid=1, cpu_s=0.1)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    with pytest.raises(RevisionConflict, match="claude free.state"):
        quota_path.refresh("sw", "same", parent.store, object(), parent.runtime, 1000, parent.deadline)
    parent.applied.assert_not_called()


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
