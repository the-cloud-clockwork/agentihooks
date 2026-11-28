"""The lab admits the solo unit of a grade ahead of the grade's other units, issue 14214.

A worker runs one solo unit at a time, today the type gate unit, and the queue leases in the order of enqueue inside
a class. The scheduler used to enqueue the units of a grade in plan order, so with one warm worker of five slots the
type gate unit of a pull request head, the last of thirty, was leased 37 and 38 seconds after its grade was queued on
28 November. It now goes to the queue first.
"""

from collections.abc import Callable

import pytest

from scripts.ci_lab import leases, scheduler
from scripts.ci_lab.units import Unit
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Run, key, plan, ref, unit
from tests.ci_lab.test_scheduler import lab as lab

TYPE_GATE = "type-gate/hold-the-strict-type-checker-s-errors-per-file-to-the-base-baseline"


def typed(number: int) -> Unit:
    return Unit("static", key("static", number), (TYPE_GATE,))


def _jobs(head: str, *units: Unit) -> list[str]:
    return [scheduler.job_id(head, each) for each in units]


def _pull(run: Run, head: str, lane: str = "pr-1") -> None:
    run.push(head, lane=lane, event="pull_request", action="synchronize")


@pytest.mark.feature("lab-admits-the-solo-unit-of-a-grade-first")
def test_the_type_gate_unit_of_a_grade_is_enqueued_ahead_of_its_other_units(lab: Callable[..., Run]) -> None:
    counted, first, second, third, fourth, checker = unit(1), unit(2), unit(3), unit(4), unit(5), typed(6)
    assert leases.solo(checker)
    gates = {"test-count": (counted,), "lint": (first, second, third, fourth), "type-gate": (checker,)}
    run = lab({HEAD_A: plan(gates)})
    _pull(run, HEAD_A)
    actions = run.tick(1000)
    assert f"enqueued 6 units of {run.grade(HEAD_A).run}" in actions
    assert run.engine.queue.pending() == _jobs(HEAD_A, checker, counted, first, second, third, fourth)


@pytest.mark.feature("lab-admits-the-solo-unit-of-a-grade-first")
def test_a_five_slot_worker_leases_the_type_gate_unit_in_its_first_lease(lab: Callable[..., Run]) -> None:
    linted = [unit(number) for number in range(1, 7)]
    checker = typed(7)
    run = lab({HEAD_A: plan({"lint": tuple(linted), "type-gate": (checker,)})})
    _pull(run, HEAD_A)
    run.tick(1000)
    grants = run.lease(slots=5)
    assert [grant.job for grant in grants] == _jobs(HEAD_A, checker, *linted[:4])
    assert leases.solo(grants[0].unit)
    assert run.engine.queue.pending() == _jobs(HEAD_A, *linted[4:])


@pytest.mark.feature("lab-admits-the-solo-unit-of-a-grade-first")
def test_the_solo_units_of_a_grade_go_first_in_their_own_order_and_the_others_keep_theirs(
    lab: Callable[..., Run],
) -> None:
    first, early, second, late, third = unit(1), typed(2), unit(3), typed(4), unit(5)
    gates = {"lint": (first,), "type-gate": (early,), "count": (second,), "checker": (late,), "format": (third,)}
    run = lab({HEAD_A: plan(gates)})
    _pull(run, HEAD_A)
    run.tick(1000)
    assert run.engine.queue.pending() == _jobs(HEAD_A, early, late, first, second, third)


@pytest.mark.feature("lab-admits-the-solo-unit-of-a-grade-first")
def test_a_grade_keeps_its_units_in_plan_order_whatever_the_order_they_were_enqueued_in(
    lab: Callable[..., Run],
) -> None:
    counted, first, second, checker = unit(1), unit(2), unit(3), typed(4)
    run = lab({HEAD_A: plan({"test-count": (counted,), "lint": (first, second), "type-gate": (checker,)})})
    _pull(run, HEAD_A)
    run.tick(1000)
    grade = run.grade(HEAD_A)
    assert list(grade.units) == [ref(each) for each in (counted, first, second, checker)]
    assert grade.gates == {
        "test-count": [ref(counted)],
        "lint": [ref(first), ref(second)],
        "type-gate": [ref(checker)],
    }
    assert [slot.held for slot in grade.units.values()] == [False, False, False, False]
    assert [slot.job for slot in grade.units.values()] == _jobs(HEAD_A, counted, first, second, checker)


@pytest.mark.feature("lab-admits-the-solo-unit-of-a-grade-first")
def test_a_grade_with_no_solo_unit_is_enqueued_in_plan_order(lab: Callable[..., Run]) -> None:
    counted, first, second = unit(1), unit(2), unit(3)
    run = lab({HEAD_A: plan({"test-count": (counted,), "lint": (first, second)})})
    _pull(run, HEAD_A)
    run.tick(1000)
    assert run.engine.queue.pending() == _jobs(HEAD_A, counted, first, second)


@pytest.mark.feature("lab-admits-the-solo-unit-of-a-grade-first")
def test_backfill_with_one_free_slot_admits_the_solo_unit_of_its_grade_first(lab: Callable[..., Run]) -> None:
    first, second, checker = unit(1), unit(2), typed(3)
    run = lab({HEAD_A: plan({"lint": (first, second), "type-gate": (checker,)})})
    run.engine.queue.offer("worker", 1, 1000)
    run.push(HEAD_A, lane="sweep", event="backfill")
    run.tick(1000)
    assert run.engine.queue.pending() == _jobs(HEAD_A, checker)
    assert [slot.held for slot in run.grade(HEAD_A).units.values()] == [True, True, False]


@pytest.mark.feature("lab-admits-the-solo-unit-of-a-grade-first")
def test_the_solo_unit_of_a_later_grade_leaves_the_jobs_already_enqueued_in_their_place(
    lab: Callable[..., Run],
) -> None:
    older, newer, checker = unit(1), unit(2), typed(3)
    run = lab({HEAD_A: plan({"lint": (older,)}), HEAD_B: plan({"lint": (newer,), "type-gate": (checker,)})})
    _pull(run, HEAD_A, lane="pr-1")
    run.tick(1000)
    _pull(run, HEAD_B, lane="pr-2")
    run.tick(2000)
    assert run.engine.queue.pending() == [*_jobs(HEAD_A, older), *_jobs(HEAD_B, checker, newer)]
