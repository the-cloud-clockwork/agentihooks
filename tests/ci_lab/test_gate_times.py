"""A closed grade of a release gate says how long it waited to start, waited for a worker and ran, and which part was the
longest."""

from collections.abc import Callable
from typing import Any

import pytest

from scripts.ci_lab import scheduler, webhooks
from scripts.ci_lab.webhooks import HeadEvent
from tests.ci_lab.test_gate_head import recorded
from tests.ci_lab.test_scheduler import ACTOR, BASE, HEAD_A, REPO, Consumer, Run, pull_plan, unit
from tests.ci_lab.test_scheduler import lab as _runs

runs = _runs
UNITS = (unit(1), unit(2))
START, WORKER, RUNNING, REST = "to start", "for a worker", "running", "preparing or waiting to be read"


def asked(runs: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, event: str = webhooks.GATE) -> Run:
    """Return a lab that took in, at 61 seconds, a head whose event was sent at 1 second."""
    run = runs({HEAD_A: pull_plan({"lint": UNITS})})
    monkeypatch.setattr(run.lab.expander, "gate_base", lambda repo, head, named: BASE, raising=False)
    head = HeadEvent(event, REPO, HEAD_A, BASE, ACTOR, "completed")
    run.lab.inbox.pending.append(scheduler.Head(head, f"gate/{HEAD_A}", asked_ms=1_000))
    run.tick(61_000)
    return run


def graded(run: Run, leased_ms: int, seconds: float) -> None:
    """Let a worker lease one unit at the time given and pass it after the seconds given."""
    run.lab.now = leased_ms
    [grant] = run.lease()
    run.finish(grant, "passed", {"seconds": seconds})


def shown(run: Run) -> dict[str, Any]:
    [found] = run.engine.grades_of(HEAD_A)
    return found


@pytest.mark.feature("lab-gate-grade-times")
def test_a_closed_gate_grade_splits_its_time_by_the_unit_that_finished_last(
    runs: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = asked(runs, monkeypatch)
    assert "timing" not in shown(run)
    graded(run, 71_000, 9.0)
    graded(run, 72_000, 1.0)
    told = f"gate {HEAD_A} took 99 s: 60 s {START}, 10 s {WORKER}, 9 s {RUNNING}, 20 s {REST}; longest: {START}"
    assert told in run.tick(100_000)
    assert shown(run)["timing"] == {START: 60, WORKER: 10, RUNNING: 9, REST: 20}


@pytest.mark.feature("lab-gate-grade-times")
@pytest.mark.parametrize(
    ("leased_ms", "seconds", "closed_ms", "longest"),
    [
        (400_000, 1.0, 402_000, WORKER),
        (62_000, 300.0, 370_000, RUNNING),
        (62_000, 1.0, 1_500_000, REST),
    ],
    ids=["worker", "running", "scheduler"],
)
def test_the_longest_part_of_a_late_gate_grade_is_named(
    runs: Callable[..., Run],
    monkeypatch: pytest.MonkeyPatch,
    leased_ms: int,
    seconds: float,
    closed_ms: int,
    longest: str,
) -> None:
    run = asked(runs, monkeypatch)
    graded(run, leased_ms, seconds)
    graded(run, leased_ms, 0.0)
    [told] = [line for line in run.tick(closed_ms) if line.startswith("gate ")]
    assert told.endswith(f"; longest: {longest}")


@pytest.mark.feature("lab-gate-grade-times")
def test_a_gate_grade_the_cache_answers_needs_no_worker(
    runs: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = runs({HEAD_A: pull_plan({"lint": UNITS})})
    for item in UNITS:
        run.cache(item)
    monkeypatch.setattr(run.lab.expander, "gate_base", lambda repo, head, named: BASE, raising=False)
    head = HeadEvent(webhooks.GATE, REPO, HEAD_A, "", ACTOR, "completed")
    run.lab.inbox.pending.append(scheduler.Head(head, f"gate/{HEAD_A}", asked_ms=1_000))
    run.tick(61_000)
    assert shown(run)["timing"] == {START: 60, WORKER: 0, RUNNING: 0, REST: 0}


@pytest.mark.feature("lab-gate-grade-times")
def test_a_unit_another_grade_of_the_head_began_counts_from_the_start_of_the_gate_grade(
    runs: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = runs({HEAD_A: pull_plan({"lint": UNITS})})
    monkeypatch.setattr(run.lab.expander, "gate_base", lambda repo, head, named: "1" * 40, raising=False)
    run.push(HEAD_A, event="notice")
    run.tick(1_000)
    [first] = run.lease(ttl_ms=600_000)
    [second] = run.lease(ttl_ms=600_000)
    head = HeadEvent(webhooks.GATE, REPO, HEAD_A, "", ACTOR, "completed")
    run.lab.inbox.pending.append(scheduler.Head(head, f"gate/{HEAD_A}", asked_ms=50_000))
    run.tick(60_000)
    run.finish(first, "passed", {"seconds": 71.0})
    run.finish(second, "passed", {"seconds": 5.0})
    run.tick(80_000)
    [timing] = [found["timing"] for found in run.engine.grades_of(HEAD_A) if "timing" in found]
    assert timing == {START: 10, WORKER: 0, RUNNING: 12, REST: 8}


@pytest.mark.feature("lab-gate-grade-times")
def test_a_unit_that_reports_more_seconds_than_passed_leaves_no_part_below_zero(
    runs: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = asked(runs, monkeypatch)
    graded(run, 62_000, 300.0)
    graded(run, 62_000, 0.0)
    run.tick(70_000)
    assert shown(run)["timing"] == {START: 60, WORKER: 1, RUNNING: 8, REST: 0}


@pytest.mark.feature("lab-gate-grade-times")
def test_a_store_that_fails_while_the_times_are_read_leaves_the_grade_live_for_the_next_pass(
    runs: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = asked(runs, monkeypatch)
    graded(run, 62_000, 1.0)
    graded(run, 62_000, 1.0)

    def refuse(kind: str, key: str) -> None:
        raise RuntimeError("the store is gone")

    with monkeypatch.context() as broken:
        broken.setattr(run.engine.store, "get", refuse)
        with pytest.raises(RuntimeError, match="the store is gone"):
            run.tick(100_000)
    assert run.lab.client.smembers(scheduler.LIVE) == {run.grade(HEAD_A).run}
    run.tick(110_000)
    assert shown(run)["timing"][START] == 60


@pytest.mark.feature("lab-gate-grade-times")
def test_a_grade_no_gate_run_asked_for_tells_no_times(
    runs: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = asked(runs, monkeypatch, event="pull_request")
    graded(run, 62_000, 1.0)
    graded(run, 62_000, 1.0)
    assert not [line for line in run.tick(100_000) if line.startswith("gate ")]
    assert "timing" not in shown(run)


@pytest.mark.feature("lab-gate-grade-times")
@pytest.mark.parametrize("fault", ["", "no line", "a line for every grade"])
def test_the_registered_check_fails_once_a_gate_grade_does_not_tell_its_times(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.ci_lab import gate_times
    from scripts.feature_checks import gate_grade_times
    from scripts.swarm import fresh_proof

    if fault:
        lines = [gate_grade_times.LINE] if fault == "a line for every grade" else []
        monkeypatch.setattr(gate_times, "told", lambda *_: lines)
    assert gate_grade_times.told() is not bool(fault)
    assert fresh_proof.CHECKS["lab-gate-grade-times"] is gate_grade_times.told


@pytest.mark.feature("lab-gate-grade-times")
def test_the_inbox_dates_a_gate_head_by_the_event_that_asked_for_it() -> None:
    delivery = recorded()
    [head] = scheduler.BusInbox(Consumer([delivery])).heads()
    assert head.asked_ms == delivery.event.time
