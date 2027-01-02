"""The head a gate waits for takes the dev place of the CI lab once the required check of the whole grade before it
ended. That grade is not replaced: its mutation units stay, lease behind the units of the new grade and each ends with a
result; only the four hour limit ends the ones still pending."""

from collections.abc import Callable

import pytest

from scripts.ci_lab import queue, scheduler
from scripts.ci_lab.units import Priority, Unit
from tests.ci_lab.test_green_gate_heads import _ended
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Run, plan, unit
from tests.ci_lab.test_scheduler_push_lane import (
    DEV_LANE,
    LIMIT,
    _emptied,
    _GateApart,
    _gated,
    _on_dev,
    _pushed,
    _restarted,
)
from tests.ci_lab.test_scheduler_push_lane import lab as lab

LINT, STATS, MUTANT, NEXT, GATE = unit(1), unit(2, "stats"), unit(3, "mutant"), unit(4), unit(9)
MUTATION = {scheduler.job_id(HEAD_A, STATS), scheduler.job_id(HEAD_A, MUTANT)}
Waits = Callable[[Run, str], None]


def _whole(run: Run, head: str) -> scheduler.State:
    return next(grade for grade in run.grades() if grade.head == head and grade.lane == "dev")


def _named(lab: Callable[..., Run], decided: bool, held: Waits = _gated) -> Run:
    """A lab that grades whole a head a gate waits for, its stats and mutant unit pending, while a newer push waits;
    decided says whether the one unit its required check folds has ended, held how the gate came to wait for it."""
    groups = {"lint": (LINT,), "mutation-stats": (STATS,), "mutation": (MUTANT,)}
    plans = {HEAD_A: plan(groups), HEAD_B: plan({"lint": (NEXT,)})}
    run = lab(plans)
    run.lab.expander = _GateApart(plans)
    run = _restarted(run)
    run.cache(GATE)
    if decided:
        run.cache(LINT)
    _pushed(run, HEAD_A)
    run.tick(1000)
    held(run, HEAD_A)
    run.tick(1100)
    _pushed(run, HEAD_B)
    run.tick(1200)
    assert _on_dev(run) == [HEAD_A]
    return run


def _outcomes(run: Run, name: str) -> dict[str, str]:
    grade = run.engine.grade(name)
    assert grade is not None
    return {slot.kind: slot.outcome for slot in grade.units.values()}


@pytest.mark.feature("lab-gate-head-takes-dev-place")
@pytest.mark.parametrize("waits", [_gated, _ended], ids=["named-by-a-gate-run", "its-gate-ended-green"])
@pytest.mark.parametrize("held", [_gated, _ended], ids=["before-it-named-by-a-gate-run", "before-it-ended-green"])
def test_the_head_a_gate_waits_for_starts_once_the_required_check_of_the_grade_before_it_ended(
    lab: Callable[..., Run], waits: Waits, held: Waits
) -> None:
    run = _named(lab, decided=True, held=held)
    earlier = _whole(run, HEAD_A).run
    waits(run, HEAD_B)
    run.tick(1300)
    run.tick(1400)
    assert _on_dev(run) == [HEAD_A, HEAD_B]
    assert run.lab.client.get(scheduler.LANES + DEV_LANE) == _whole(run, HEAD_B).run
    kept = run.engine.grade(earlier)
    assert kept is not None and not kept.superseded
    assert MUTATION <= set(run.engine.queue.pending())
    _emptied(run, 1500)
    assert _outcomes(run, earlier) == {"static": "passed", "stats": "passed", "mutant": "passed"}
    assert run.lab.poster.moves(HEAD_A, "mutation-stats")[-1] == ("completed", "success")
    assert run.lab.poster.moves(HEAD_A, "mutation")[-1] == ("completed", "success")
    assert run.lab.client.hgetall(scheduler.WAITING) == {}


@pytest.mark.feature("lab-gate-head-takes-dev-place")
def test_the_head_a_gate_run_names_waits_while_the_required_check_of_the_grade_before_it_runs(
    lab: Callable[..., Run],
) -> None:
    run = _named(lab, decided=False)
    earlier = _whole(run, HEAD_A).run
    _gated(run, HEAD_B)
    run.tick(1300)
    run.tick(1400)
    assert _on_dev(run) == [HEAD_A]
    grants = {grant.job: grant for grant in run.lease(slots=10, ttl_ms=10_000)}
    run.finish(grants.pop(scheduler.job_id(HEAD_A, LINT)), "passed", {})
    run.tick(1500)
    run.tick(1600)
    assert _on_dev(run) == [HEAD_A, HEAD_B]
    assert set(grants) == MUTATION
    for grant in grants.values():
        run.finish(grant, "passed", {})
    run.tick(1700)
    assert _outcomes(run, earlier) == {"static": "passed", "stats": "passed", "mutant": "passed"}
    assert run.lab.poster.moves(HEAD_A, "mutation")[-1] == ("completed", "success")


@pytest.mark.feature("lab-gate-head-takes-dev-place")
def test_the_units_of_the_grade_that_took_the_place_lease_before_the_mutation_units_of_the_grade_before_it(
    lab: Callable[..., Run],
) -> None:
    run = _named(lab, decided=True)
    _gated(run, HEAD_B)
    run.tick(1300)
    run.tick(1400)
    ahead = scheduler.job_id(HEAD_B, NEXT)
    assert run.engine.queue.pending() == [ahead, scheduler.job_id(HEAD_A, STATS), scheduler.job_id(HEAD_A, MUTANT)]
    assert [grant.job for grant in run.lease()] == [ahead]


@pytest.mark.feature("lab-gate-head-takes-dev-place")
def test_a_grade_that_gave_the_dev_place_away_ends_its_pending_units_once_it_is_four_hours_old(
    lab: Callable[..., Run],
) -> None:
    run = _named(lab, decided=True)
    earlier = _whole(run, HEAD_A).run
    _gated(run, HEAD_B)
    run.tick(1300)
    run.tick(1400)
    assert _on_dev(run) == [HEAD_A, HEAD_B]
    run.tick(999 + LIMIT)
    assert MUTATION <= set(run.engine.queue.pending())
    ended = f"ended 2 pending units of {earlier}, live for 240 minutes: it gave the dev place away"
    assert ended in run.tick(1000 + LIMIT)
    assert not MUTATION & set(run.engine.queue.pending())
    run.tick(1100 + LIMIT)
    assert run.lab.poster.moves(HEAD_A, "mutation")[-1] == ("completed", "neutral")


@pytest.mark.feature("lab-gate-head-takes-dev-place")
def test_a_head_of_the_dev_push_class_sorts_behind_its_class_when_demoted_there_and_no_other_class_moves() -> None:
    from tests.store_double import StoreDouble

    jobs = queue.Queue(StoreDouble())
    dev, merge = int(Priority.PROMOTION), int(Priority.QUEUE)
    jobs.enqueue([Unit("mutant", "m", ("m",))], "earlier", {}, rank=dev)
    jobs.enqueue([Unit("test", "q", ("q",))], "earlier", {}, rank=merge)
    jobs.enqueue([Unit("test", "t", ("t",))], "later", {}, rank=dev)
    jobs.enqueue([Unit("test", "b", ("b",))], "backfill", {}, rank=int(Priority.BACKFILL))
    assert jobs.demote("earlier", dev) == ["earlier:mutant:m"]
    assert jobs.demote("earlier", dev) == []
    jobs.enqueue([Unit("test", "u", ("u",))], "later", {}, rank=dev)
    assert jobs.pending() == ["earlier:test:q", "later:test:t", "later:test:u", "earlier:mutant:m", "backfill:test:b"]
