"""The lab scheduler grades a push in the promotion class only on a named lane.

A push to dev travels with dev as its lane, so a newer push to dev replaces the one waiting and starts once the one
being graded ends; a push to any other branch holds no head; a push whose lane is its own head is asked no grade; and the
first pass of a scheduler retires the promotion work stored under its own head as lane.
"""

import json
import weakref
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.ci_lab import expand_tests, rerun_rows, scheduler, webhooks
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.units import Priority
from scripts.ci_lab.webhooks import HeadEvent, envelope
from tests.ci_lab.test_scheduler import (
    ACTOR,
    BASE,
    HEAD_A,
    HEAD_B,
    REPO,
    Consumer,
    Delivery,
    Expander,
    Inbox,
    Lab,
    Run,
    fake_redis,
    plan,
    unit,
)
from tests.ci_lab.test_scheduler_stale_heads import Listed, Wanted

HEAD_C = "e" * 40
PROMOTION = int(Priority.PROMOTION)
DEV_LANE = f"{REPO}|dev|{PROMOTION}"
LIMIT = 4 * 60 * 60_000


@pytest.fixture
def lab(tmp_path: Path) -> Callable[..., Run]:
    def make(plans: dict[str, scheduler.Plan], quiet_ms: int = 0) -> Run:
        state = Lab(fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), Expander(plans))
        return Run(state, state.build(quiet_ms, Policy()))

    return make


def _restarted(run: Run, quiet_ms: int = 0) -> Run:
    return Run(run.lab, run.lab.build(quiet_ms, Policy()))


def _pushed(run: Run, head: str, ref: str = "refs/heads/dev", at: int = 0) -> None:
    payload = {
        "ref": ref,
        "before": BASE,
        "after": head,
        "deleted": False,
        "repository": {"html_url": REPO, **({"pushed_at": at} if at else {})},
        "sender": {"login": ACTOR},
    }
    deliveries = [Delivery(envelope(event)) for event in webhooks.head_events("push", payload)]
    run.lab.inbox.pending.extend(scheduler.BusInbox(Consumer([*deliveries])).heads())


def _unbranched(run: Run, head: str, lane: str) -> None:
    """Store the promotion work the head holds on the lane under the head itself as lane, the stored shape of a push
    that named no branch."""
    client = run.lab.client
    held = client.hget(scheduler.WAITING, f"{REPO}|{lane}|{PROMOTION}")
    if held is not None:
        client.hdel(scheduler.WAITING, f"{REPO}|{lane}|{PROMOTION}")
        client.hset(scheduler.WAITING, f"{REPO}|{head}|{PROMOTION}", json.dumps({**json.loads(held), "lane": head}))
    for grade in run.grades():
        if grade.head == head and grade.tier == PROMOTION:
            key = scheduler.GRADES + grade.run
            client.set(key, json.dumps({**scheduler.grade_document(client.hgetall(key)), "lane": head}))


def _swept(waiting: int, live: int, units: int) -> str:
    return (
        f"retired the promotion grades of pushes that named no branch: {waiting} waiting heads dropped, "
        f"{live} live grades retired, {units} pending units dropped"
    )


def _sweeps(actions: list[str]) -> list[str]:
    return [action for action in actions if "retired the promotion grades of pushes" in action]


def _runs(run: Run) -> set[str]:
    return {grade.run for grade in run.grades()}


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_a_newer_push_to_dev_replaces_the_push_waiting_on_the_dev_lane(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})}, quiet_ms=500)
    _pushed(run, HEAD_A)
    run.tick(1000)
    _pushed(run, HEAD_B)
    run.tick(1100)
    waiting = run.lab.client.hgetall(scheduler.WAITING)
    assert list(waiting) == [DEV_LANE]
    assert json.loads(waiting[DEV_LANE])["request"]["head"] == HEAD_B
    assert run.grades() == []


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_a_late_repeat_of_an_older_push_replaces_neither_the_waiting_push_nor_the_live_grade(
    lab: Callable[..., Run],
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})}, quiet_ms=500)
    _pushed(run, HEAD_A, at=100)
    run.tick(1000)
    _pushed(run, HEAD_B, at=200)
    run.tick(1100)
    _pushed(run, HEAD_A, at=100)
    late = f"left out {HEAD_A} on dev: a newer event of its lane came before it"
    assert late in run.tick(1200)
    assert json.loads(run.lab.client.hget(scheduler.WAITING, DEV_LANE))["request"]["head"] == HEAD_B
    run.tick(1700)
    _pushed(run, HEAD_A, at=100)
    assert late in run.tick(1800)
    run.tick(2400)
    [grade] = run.grades()
    assert (grade.head, grade.superseded) == (HEAD_B, False)
    assert run.lab.client.hgetall(scheduler.WAITING) == {}


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_a_newer_push_to_dev_waits_for_the_dev_grade_before_it_and_the_newest_goes_next(
    lab: Callable[..., Run],
) -> None:
    first, second, third = unit(1), unit(2), unit(3)
    run = lab({head: plan({"lint": (one,)}) for head, one in ((HEAD_A, first), (HEAD_B, second), (HEAD_C, third))})
    _pushed(run, HEAD_A)
    run.tick(1000)
    _pushed(run, HEAD_B)
    run.tick(1100)
    _pushed(run, HEAD_C)
    run.tick(1200)
    assert [grade.head for grade in run.grades()] == [HEAD_A]
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, first)]
    run.finish(run.lease()[0], "passed", {})
    actions = run.tick(1300) + run.tick(1400)
    assert any(action.startswith("completed") and action.endswith("success") for action in actions)
    assert run.grade(HEAD_C).lane == "dev"
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_C, third)]


def _gated(run: Run, head: str) -> None:
    """Hand the lab the head of a gate run on dev, whose own grade runs no test unit."""
    run.lab.inbox.pending.append(
        scheduler.Head(HeadEvent("gate", REPO, head, BASE, ACTOR, "completed"), f"gate/{head}")
    )


def _on_dev(run: Run) -> list[str]:
    """The heads graded on the dev lane, the first begun first."""
    return [grade.head for grade in sorted(run.grades(), key=lambda grade: grade.started_ms) if grade.lane == "dev"]


def _emptied(run: Run, at: int) -> None:
    """Pass every unit that waits and let the grades close."""
    for lease in run.lease(slots=10):
        run.finish(lease, "passed", {})
    for later in range(3):
        run.tick(at + later)


@pytest.mark.feature("lab-gate-head-whole-grade-first")
def test_a_free_lab_grades_the_dev_head_a_gate_run_names_before_a_newer_push(lab: Callable[..., Run]) -> None:
    run = lab(
        {head: plan({"lint": (unit(number),)}) for number, head in enumerate((HEAD_A, HEAD_B, HEAD_C), start=1)},
    )
    _pushed(run, HEAD_A)
    run.tick(1000)
    _pushed(run, HEAD_B)
    run.tick(1100)
    _pushed(run, HEAD_C)
    run.tick(1200)
    _gated(run, HEAD_B)
    run.tick(1300)
    assert _on_dev(run) == [HEAD_A]
    _emptied(run, 1400)
    _emptied(run, 1500)
    assert _on_dev(run) == [HEAD_A, HEAD_B, HEAD_C]
    assert run.lab.client.hgetall(scheduler.WAITING) == {}


@pytest.mark.feature("lab-gate-head-whole-grade-first")
def test_the_newest_push_a_gate_run_names_against_another_base_is_graded_whole_once(lab: Callable[..., Run]) -> None:
    named = replace(plan({"lint": (unit(2),)}), grader="9" * 40)
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: named})
    _pushed(run, HEAD_A)
    run.tick(1000)
    _pushed(run, HEAD_B)
    run.tick(1100)
    _gated(run, HEAD_B)
    run.tick(1200)
    _emptied(run, 1300)
    _emptied(run, 1400)
    assert _on_dev(run) == [HEAD_A, HEAD_B]


@pytest.mark.feature("lab-gate-head-whole-grade-first")
def test_a_gate_run_of_a_dev_head_with_a_whole_grade_asks_for_no_second_one(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})})
    _pushed(run, HEAD_A)
    run.tick(1000)
    _emptied(run, 1100)
    _gated(run, HEAD_A)
    _pushed(run, HEAD_B)
    run.tick(1200)
    run.tick(1300)
    assert _on_dev(run) == [HEAD_A, HEAD_B]


@pytest.mark.feature("lab-named-head-keeps-mutation")
def test_a_newer_push_to_dev_leaves_the_mutation_units_of_a_head_a_gate_run_names(lab: Callable[..., Run]) -> None:
    stats, mutant = unit(1, "stats"), unit(2, "mutant")
    plans = {HEAD_A: plan({"mutation-stats": (stats,), "mutation": (mutant,)}), HEAD_B: plan({"lint": (unit(3),)})}
    run = lab(plans)
    _pushed(run, HEAD_A)
    run.tick(1000)
    named = run.grade(HEAD_A).run
    plans[HEAD_A] = plan({"lint": (unit(4),)})
    _gated(run, HEAD_A)
    run.tick(1100)
    _pushed(run, HEAD_B)
    run.tick(1200)
    assert {scheduler.job_id(HEAD_A, item) for item in (stats, mutant)} <= set(run.engine.queue.pending())
    assert _on_dev(run) == [HEAD_A]
    _emptied(run, 1300)
    whole = run.engine.grade(named)
    assert whole is not None
    assert {slot.kind: slot.outcome for slot in whole.units.values()} == {"stats": "passed", "mutant": "passed"}
    assert run.lab.poster.moves(HEAD_A, "mutation")[-1] == ("completed", "success")
    _emptied(run, 1400)
    assert _on_dev(run) == [HEAD_A, HEAD_B]


@pytest.mark.feature("lab-named-head-keeps-mutation")
def test_a_head_a_gate_run_names_lets_its_mutation_units_go_once_its_grade_is_four_hours_old(
    lab: Callable[..., Run],
) -> None:
    mutant = unit(1, "mutant")
    plans = {HEAD_A: plan({"mutation": (mutant,)}), HEAD_B: plan({"lint": (unit(2),)})}
    run = lab(plans)
    _pushed(run, HEAD_A)
    run.tick(1000)
    plans[HEAD_A] = plan({"lint": (unit(3),)})
    _gated(run, HEAD_A)
    _pushed(run, HEAD_B)
    run.tick(999 + LIMIT)
    assert scheduler.job_id(HEAD_A, mutant) in run.engine.queue.pending()
    run.tick(1000 + LIMIT)
    assert scheduler.job_id(HEAD_A, mutant) not in run.engine.queue.pending()
    assert run.lab.poster.moves(HEAD_A, "mutation")[-1] == ("completed", "neutral")


def _kinds(run: Run, head: str) -> list[dict[str, str]]:
    """The outcome of each unit by kind in every whole grade of a head, the first begun first."""
    grades = sorted((grade for grade in run.grades() if grade.head == head), key=lambda grade: grade.started_ms)
    return [{slot.kind: slot.outcome for slot in grade.units.values()} for grade in grades if grade.lane == "dev"]


class _GateApart(Expander):
    """Plans a gate run's own grade with one static unit, as the lab plans no test or mutation unit for it."""

    def expand(self, request: GradeRequest) -> scheduler.Plan:
        whole = super().expand(request)
        return replace(whole, gates=plan({"count": (unit(9),)}).gates) if request.gate else whole


def _overtaken(lab: Callable[..., Run]) -> Run:
    """A lab whose dev grade of the first head lost its mutation units to a newer push and still runs its lint unit."""
    groups = {"lint": (unit(1),), "mutation-stats": (unit(2, "stats"),), "mutation": (unit(3, "mutant"),)}
    plans = {HEAD_A: plan(groups), HEAD_B: plan({"lint": (unit(4),)}), HEAD_C: plan({"lint": (unit(5),)})}
    run = lab(plans)
    run.lab.expander = _GateApart(plans)
    run = _restarted(run)
    _pushed(run, HEAD_A)
    run.tick(1000)
    _pushed(run, HEAD_B)
    run.tick(1100)
    assert _kinds(run, HEAD_A) == [{"static": "", "stats": "dropped", "mutant": "dropped"}]
    return run


@pytest.mark.feature("lab-named-head-keeps-mutation")
def test_a_gate_run_that_names_a_head_after_its_mutation_units_went_gets_a_result_for_each(
    lab: Callable[..., Run],
) -> None:
    run = _overtaken(lab)
    _emptied(run, 1200)
    _pushed(run, HEAD_C)
    _gated(run, HEAD_A)
    run.tick(1300)
    _emptied(run, 1400)
    assert _on_dev(run) == [HEAD_A, HEAD_B, HEAD_A]
    assert {job.split(":")[1] for job in run.engine.queue.pending()} == {"stats", "mutant"}
    _emptied(run, 1500)
    assert _kinds(run, HEAD_A)[-1] == {"static": "passed", "stats": "passed", "mutant": "passed"}
    assert run.lab.poster.moves(HEAD_A, "mutation")[-1] == ("completed", "success")
    _gated(run, HEAD_A)
    _emptied(run, 1600)
    _emptied(run, 1700)
    assert _on_dev(run) == [HEAD_A, HEAD_B, HEAD_A, HEAD_C]


@pytest.mark.feature("lab-named-head-keeps-mutation")
def test_a_gate_run_that_names_a_head_still_graded_without_its_mutation_units_gets_them_back(
    lab: Callable[..., Run],
) -> None:
    run = _overtaken(lab)
    [leased] = run.lease(slots=10)
    run.tick(1150)
    _gated(run, HEAD_A)
    run.tick(1200)
    run.tick(1201)
    assert _on_dev(run) == [HEAD_A, HEAD_A]
    assert ("completed", "cancelled") in run.lab.poster.moves(HEAD_A, "lint")
    run.finish(leased, "passed", {})
    _emptied(run, 1300)
    assert _kinds(run, HEAD_A)[-1] == {"static": "passed", "stats": "passed", "mutant": "passed"}
    for check in ("lint", "mutation-stats", "mutation", "required"):
        assert run.lab.poster.moves(HEAD_A, check)[-1][0] == "completed", check
    _emptied(run, 1400)
    assert _on_dev(run) == [HEAD_A, HEAD_A, HEAD_B]


@pytest.mark.feature("lab-named-head-keeps-mutation")
def test_a_head_no_gate_run_names_gets_no_second_grade_for_its_dropped_mutation_units(
    lab: Callable[..., Run],
) -> None:
    run = _overtaken(lab)
    _pushed(run, HEAD_A)
    run.tick(1200)
    _emptied(run, 1300)
    assert _on_dev(run) == [HEAD_A]
    assert _kinds(run, HEAD_A) == [{"static": "passed", "stats": "dropped", "mutant": "dropped"}]


@pytest.mark.feature("lab-dev-push-window-keeps-its-start")
def test_a_newer_push_to_dev_starts_at_the_end_of_the_window_of_the_push_it_replaces(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})}, quiet_ms=500)
    _pushed(run, HEAD_A)
    run.tick(1000)
    _pushed(run, HEAD_B)
    run.tick(1400)
    run.tick(1499)
    assert run.grades() == []
    run.tick(1500)
    assert [grade.head for grade in run.grades()] == [HEAD_B]


@pytest.mark.feature("lab-dev-push-window-keeps-its-start")
def test_the_newest_push_to_dev_is_graded_although_every_pass_takes_in_another(lab: Callable[..., Run]) -> None:
    run = lab({head: plan({"lint": (unit(1),)}) for head in (HEAD_A, HEAD_B, HEAD_C)}, quiet_ms=500)
    _pushed(run, HEAD_A)
    run.tick(1000)
    _pushed(run, HEAD_B)
    run.tick(1400)
    _pushed(run, HEAD_C)
    run.tick(1800)
    assert [grade.head for grade in run.grades()] == [HEAD_C]
    assert run.lab.client.hgetall(scheduler.WAITING) == {}


@pytest.mark.feature("lab-newer-push-ends-mutation")
def test_a_newer_push_to_dev_ends_the_pending_mutation_units_before_it_and_is_graded_on_the_next_pass(
    lab: Callable[..., Run],
) -> None:
    newer = unit(4)
    old = {"mutation-stats": (unit(1, "stats"),), "mutation": (unit(2, "mutant"), unit(3, "mutant"))}
    run = lab({HEAD_A: plan(old), HEAD_B: plan({"lint": (newer,)})})
    _pushed(run, HEAD_A)
    run.tick(1000)
    before = run.grade(HEAD_A).run
    assert len(run.engine.queue.pending()) == 3
    _pushed(run, HEAD_B)
    actions = run.tick(1100)
    assert f"ended 3 pending mutation units of {before}: {HEAD_B} waits on dev" in actions
    assert f"completed {before} success" in actions
    assert run.lab.poster.moves(HEAD_A, "mutation")[-1] == ("completed", "neutral")
    run.tick(1200)
    assert run.grade(HEAD_B).lane == "dev"
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, newer)]


@pytest.mark.feature("lab-newer-push-ends-mutation")
def test_a_newer_push_to_dev_waits_for_the_static_units_and_the_leased_mutation_unit_before_it(
    lab: Callable[..., Run],
) -> None:
    leased, dropped, static = unit(1, "mutant"), unit(2, "mutant"), unit(3)
    run = lab({HEAD_A: plan({"mutation": (leased, dropped), "lint": (static,)}), HEAD_B: plan({"lint": (unit(4),)})})
    _pushed(run, HEAD_A)
    run.tick(1000)
    held = run.lease(slots=1, ttl_ms=10_000)[0]
    assert held.job == scheduler.job_id(HEAD_A, leased)
    _pushed(run, HEAD_B)
    run.tick(1100)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, static)]
    assert [grade.head for grade in run.grades()] == [HEAD_A]
    run.finish(held, "passed", {})
    run.finish(run.lease()[0], "passed", {})
    run.tick(1200)
    run.tick(1300)
    assert run.lab.poster.moves(HEAD_A, "lint")[-1] == ("completed", "success")
    assert run.grade(HEAD_B).lane == "dev"


@pytest.mark.feature("lab-newer-push-ends-mutation")
def test_a_mutation_unit_another_live_grade_holds_outlives_a_newer_push_to_dev(lab: Callable[..., Run]) -> None:
    shared = unit(1, "mutant")
    run = lab({HEAD_A: plan({"mutation": (shared,)}), HEAD_B: plan({"lint": (unit(2),)})})
    run.push(HEAD_A, lane="feature", event="pull_request", action="opened")
    _pushed(run, HEAD_A)
    run.tick(1000)
    _pushed(run, HEAD_B)
    run.tick(1100)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, shared)]
    assert [slot.outcome for grade in run.grades() if grade.head == HEAD_A for slot in grade.units.values()] == ["", ""]


@pytest.mark.feature("lab-newer-push-ends-mutation")
def test_the_mutation_units_of_the_newest_push_to_dev_stay(lab: Callable[..., Run]) -> None:
    kept = unit(1, "mutant")
    run = lab({HEAD_A: plan({"mutation": (kept,)}), HEAD_B: plan({"lint": (unit(2),)})})
    _pushed(run, HEAD_A)
    run.push(HEAD_B, lane="feature", event="pull_request", action="opened")
    run.tick(1000)
    _pushed(run, HEAD_A)
    run.tick(1100)
    assert scheduler.job_id(HEAD_A, kept) in run.engine.queue.pending()


@pytest.mark.feature("lab-newer-push-ends-mutation")
def test_a_pass_cut_before_it_stores_the_ended_units_still_closes_the_dev_grade(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({HEAD_A: plan({"mutation": (unit(1, "mutant"),)}), HEAD_B: plan({"lint": (unit(2),)})})
    _pushed(run, HEAD_A)
    run.tick(1000)
    before = run.grade(HEAD_A).run
    _pushed(run, HEAD_B)

    def cut(state: scheduler.State) -> None:
        raise ConnectionError(state.run)

    with monkeypatch.context() as patched:
        patched.setattr(run.engine, "save", cut)
        with pytest.raises(ConnectionError, match=before):
            run.tick(1100)
    assert run.engine.queue.pending() == []
    assert f"completed {before} success" in run.tick(1200)
    run.tick(1300)
    assert run.grade(HEAD_B).lane == "dev"


@pytest.mark.feature("lab-old-dev-grade-lets-go")
def test_a_dev_grade_runs_on_until_four_hours_old_then_ends_its_pending_units_and_the_push_that_waits_is_graded(
    lab: Callable[..., Run],
) -> None:
    held, waiting, static, newer = unit(1), unit(2, expand_tests.KIND), unit(3), unit(4)
    run = lab({HEAD_A: plan({"lint": (held, static), "unit": (waiting,)}), HEAD_B: plan({"lint": (newer,)})})
    _pushed(run, HEAD_A)
    run.tick(1000)
    before = run.grade(HEAD_A).run
    grant = run.lease(ttl_ms=2 * LIMIT)[0]
    left = set(run.engine.queue.pending())
    assert len(left) == 2
    _pushed(run, HEAD_B)
    run.tick(999 + LIMIT)
    assert set(run.engine.queue.pending()) == left
    ended = f"ended 2 pending units of {before}, live for 240 minutes: {HEAD_B} waits on dev"
    assert ended in run.tick(1000 + LIMIT)
    assert run.engine.queue.pending() == []
    assert [grade.head for grade in run.grades()] == [HEAD_A]
    run.finish(grant, "passed", {})
    assert f"completed {before} neutral" in run.tick(1100 + LIMIT)
    run.tick(1200 + LIMIT)
    assert run.grade(HEAD_B).lane == "dev"
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, newer)]


@pytest.mark.feature("lab-old-dev-grade-lets-go")
def test_an_old_dev_grade_keeps_its_units_while_no_newer_push_waits(lab: Callable[..., Run]) -> None:
    kept = unit(1)
    run = lab({HEAD_A: plan({"lint": (kept,)})})
    _pushed(run, HEAD_A)
    run.tick(1000)
    run.tick(1000 + 2 * LIMIT)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, kept)]


@pytest.mark.feature("lab-old-dev-grade-lets-go")
def test_a_unit_another_live_grade_holds_outlives_the_end_of_an_old_dev_grade(lab: Callable[..., Run]) -> None:
    shared = unit(1)
    run = lab({HEAD_A: plan({"lint": (shared,)}), HEAD_B: plan({"lint": (unit(2),)})})
    run.push(HEAD_A, lane="feature", event="pull_request", action="opened")
    _pushed(run, HEAD_A)
    run.tick(1000)
    _pushed(run, HEAD_B)
    run.tick(1000 + LIMIT)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, shared)]


@pytest.mark.feature("lab-old-dev-grade-lets-go")
def test_the_end_of_an_old_dev_grade_removes_the_kept_flake_rows_of_a_test_unit_that_ran_again(
    lab: Callable[..., Run],
) -> None:
    run = lab({HEAD_A: plan({"unit": (unit(1, expand_tests.KIND),)}), HEAD_B: plan({"lint": (unit(2),)})})
    _pushed(run, HEAD_A)
    run.tick(1000)
    grant = run.lease()[0]
    run.finish(grant, "failed")
    job = run.engine.queue.job(grant.job)
    assert job is not None and run.engine.queue.retry(job)
    path = rerun_rows.failed_path(grant.job)
    run.lab.objects.write_once(path, b"kept rows")
    _pushed(run, HEAD_B)
    run.tick(1000 + LIMIT)
    assert run.engine.queue.pending() == []
    assert list(run.lab.objects.keys(path.rpartition("/")[0])) == []


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
@pytest.mark.parametrize("ref", ["refs/heads/feature", "refs/heads/main", "refs/heads/feature/dev"])
def test_a_push_to_a_branch_other_than_dev_holds_no_head_and_starts_no_grade(lab: Callable[..., Run], ref: str) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})})
    _pushed(run, HEAD_A, ref)
    run.tick(1000)
    assert run.lab.client.hgetall(scheduler.WAITING) == {}
    assert run.grades() == []
    assert run.engine.queue.pending() == []


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_a_push_whose_lane_is_its_own_head_is_asked_no_grade(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})}, quiet_ms=500)
    run.push(HEAD_A, lane=HEAD_A)
    run.push(HEAD_B, lane="dev")
    assert run.tick(1000)[:2] == [
        f"ignored {HEAD_A}: a push that named no branch asks for no grade",
        f"received {HEAD_B} on dev",
    ]
    assert list(run.lab.client.hgetall(scheduler.WAITING)) == [DEV_LANE]


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_a_hotfix_push_and_a_grade_ref_push_whose_lane_is_their_head_are_still_held(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})}, quiet_ms=500)
    run.lab.fixes.add(HEAD_A)
    run.push(HEAD_A, lane=HEAD_A)
    run.push(HEAD_B, lane=HEAD_B, ref=f"{scheduler.GRADE_REFS}{HEAD_B}")
    assert [action for action in run.tick(1000) if action.startswith("ignored")] == []
    assert run.grade(HEAD_A).tier == int(Priority.HOTFIX)
    assert list(run.lab.client.hgetall(scheduler.WAITING)) == [f"{REPO}|{HEAD_B}|{PROMOTION}"]


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_the_first_pass_retires_the_live_promotion_grades_stored_under_their_own_head(lab: Callable[..., Run]) -> None:
    first, second, third = unit(1), unit(2), unit(3)
    run = lab({HEAD_A: plan({"lint": (first,)}), HEAD_B: plan({"lint": (second,)}), HEAD_C: plan({"lint": (third,)})})
    run.push(HEAD_A, lane="old")
    run.push(HEAD_B, lane="dev")
    run.push(HEAD_C, lane="feature", event="pull_request", action="opened")
    run.tick(1000)
    _unbranched(run, HEAD_A, "old")
    kept = {run.grade(HEAD_B).run, run.grade(HEAD_C).run}
    assert len(_runs(run)) == 3
    again = _restarted(run)
    assert _sweeps(again.tick(1100)) == [_swept(0, 1, 1)]
    assert sorted(again.engine.queue.pending()) == [scheduler.job_id(HEAD_B, second), scheduler.job_id(HEAD_C, third)]
    assert _runs(again) == kept
    assert _sweeps(again.tick(1200)) == []
    assert _runs(again) == kept


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_the_first_pass_drops_the_waiting_promotion_heads_stored_under_their_own_head(lab: Callable[..., Run]) -> None:
    plans = {head: plan({"lint": (unit(number),)}) for number, head in enumerate((HEAD_A, HEAD_B, HEAD_C), 1)}
    run = lab(plans, quiet_ms=500)
    run.push(HEAD_A, lane="old")
    run.push(HEAD_B, lane="dev")
    run.push(HEAD_C, lane=HEAD_C, event="pull_request", action="opened")
    run.tick(1000)
    _unbranched(run, HEAD_A, "old")
    assert f"{REPO}|{HEAD_A}|{PROMOTION}" in run.lab.client.hgetall(scheduler.WAITING)
    again = _restarted(run, quiet_ms=500)
    assert _sweeps(again.tick(1100)) == [_swept(1, 0, 0)]
    assert sorted(again.lab.client.hgetall(scheduler.WAITING)) == sorted(
        [DEV_LANE, f"{REPO}|{HEAD_C}|{int(Priority.PULL_REQUEST)}"]
    )
    assert again.grades() == []


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_a_waiting_head_stored_under_its_own_head_whose_window_ended_leaves_no_grade_after_the_first_pass(
    lab: Callable[..., Run],
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, quiet_ms=500)
    run.push(HEAD_A, lane="old")
    run.tick(1000)
    _unbranched(run, HEAD_A, "old")
    again = _restarted(run, quiet_ms=500)
    assert _sweeps(again.tick(2000)) == [_swept(0, 1, 1)]
    assert again.grades() == []
    assert again.engine.queue.pending() == []
    assert again.lab.client.hgetall(scheduler.WAITING) == {}


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_the_first_pass_drops_a_waiting_promotion_head_stored_under_its_own_head_with_no_ref_recorded(
    lab: Callable[..., Run],
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, quiet_ms=500)
    run.push(HEAD_A, lane="old")
    run.tick(1000)
    _unbranched(run, HEAD_A, "old")
    client = run.lab.client
    name = f"{REPO}|{HEAD_A}|{PROMOTION}"
    held = {key: value for key, value in json.loads(client.hget(scheduler.WAITING, name)).items() if key != "ref"}
    client.hset(scheduler.WAITING, name, json.dumps(held))
    again = _restarted(run, quiet_ms=500)
    assert _sweeps(again.tick(1100)) == [_swept(1, 0, 0)]
    assert again.lab.client.hgetall(scheduler.WAITING) == {}


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_the_first_pass_keeps_a_waiting_promotion_head_that_holds_a_grade_ref(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, quiet_ms=500)
    run.push(HEAD_A, lane=HEAD_A, ref=f"{scheduler.GRADE_REFS}{HEAD_A}")
    run.tick(1000)
    again = _restarted(run, quiet_ms=500)
    assert _sweeps(again.tick(1100)) == []
    assert list(again.lab.client.hgetall(scheduler.WAITING)) == [f"{REPO}|{HEAD_A}|{PROMOTION}"]


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_a_retired_promotion_grade_keeps_the_units_of_a_head_another_live_grade_grades(
    lab: Callable[..., Run],
) -> None:
    first = unit(1)
    run = lab({HEAD_A: plan({"lint": (first,)})})
    run.push(HEAD_A, lane="old")
    run.push(HEAD_A, lane="feature", event="pull_request", action="opened")
    run.tick(1000)
    _unbranched(run, HEAD_A, "old")
    tiers = sorted(grade.tier for grade in run.grades())
    assert tiers == [int(Priority.PULL_REQUEST), PROMOTION]
    again = _restarted(run)
    assert _sweeps(again.tick(1100)) == [_swept(0, 1, 0)]
    assert [grade.tier for grade in again.grades()] == [int(Priority.PULL_REQUEST)]
    assert again.engine.queue.pending() == [scheduler.job_id(HEAD_A, first)]


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_the_first_pass_keeps_a_pull_request_grade_and_a_grade_ref_grade_whose_lane_is_their_head(
    lab: Callable[..., Run],
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})})
    run.push(HEAD_A, lane=HEAD_A, event="pull_request", action="opened")
    run.push(HEAD_B, lane=HEAD_B, ref=f"{scheduler.GRADE_REFS}{HEAD_B}")
    run.tick(1000)
    live = _runs(run)
    assert len(live) == 2
    again = _restarted(run)
    assert _sweeps(again.tick(1100)) == []
    assert _runs(again) == live
    assert len(again.engine.queue.pending()) == 2


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_the_first_pass_keeps_a_promotion_grade_on_a_named_lane(lab: Callable[..., Run]) -> None:
    first = unit(1)
    run = lab({HEAD_A: plan({"lint": (first,)})})
    run.push(HEAD_A, lane="dev")
    run.tick(1000)
    live = _runs(run)
    again = _restarted(run)
    assert _sweeps(again.tick(1100)) == []
    assert _runs(again) == live
    assert again.engine.queue.pending() == [scheduler.job_id(HEAD_A, first)]


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_a_live_promotion_grade_that_lost_its_document_is_not_read_as_a_push_with_no_branch(
    lab: Callable[..., Run],
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})})
    run.push(HEAD_A, lane="dev")
    run.tick(1000)
    run.tick(1050)
    live = run.grade(HEAD_A).run
    assert live in run.lab.client.hgetall(scheduler.ORIGINS)
    run.lab.client.delete(scheduler.GRADES + live)
    again = _restarted(run)
    assert _sweeps(again.tick(1100)) == []
    assert again.grades() == []


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_the_first_pass_holds_one_parsed_promotion_grade_at_a_time_however_many_it_retires(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    heads = [f"{number:x}" * 40 for number in range(1, 6)]
    run = lab({head: plan({"lint": (unit(number),)}) for number, head in enumerate(heads, 1)})
    for head in heads:
        run.push(head, lane=f"old-{head[0]}")
    run.tick(1000)
    for head in heads:
        _unbranched(run, head, f"old-{head[0]}")
    again = _restarted(run)
    alive: list[weakref.ref[scheduler.State]] = []
    sizes: list[int] = []
    parse = scheduler._parse

    def counted(raw: str | bytes) -> scheduler.State:
        state = parse(raw)
        alive.append(weakref.ref(state))
        sizes.append(sum(ref() is not None for ref in alive))
        return state

    monkeypatch.setattr(scheduler, "_parse", counted)
    assert _sweeps(again.tick(1100)) == [_swept(0, 5, 5)]
    assert max(sizes) <= 2


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_the_first_pass_reads_each_promotion_grade_it_keeps_once_stored_with_a_revision_or_without(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})})
    run.push(HEAD_A, lane="dev")
    run.push(HEAD_B, lane="other")
    run.tick(1000)
    run.lab.client.hdel(scheduler.REVISIONS, run.grade(HEAD_B).run)
    again = _restarted(run)
    read: list[str] = []
    grade = again.engine.grade

    def counted(name: str) -> scheduler.State | None:
        read.append(name)
        return grade(name)

    monkeypatch.setattr(again.engine, "grade", counted)
    assert _sweeps(again.tick(1100)) == []
    assert read == sorted(_runs(run))


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_the_second_pass_reads_again_a_promotion_grade_that_another_scheduler_saved_during_the_first_read(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})})
    run.push(HEAD_A, lane="dev")
    run.tick(1000)
    kept = run.grade(HEAD_A)
    again = _restarted(run)
    read: list[str] = []
    grade = again.engine.grade

    def counted(name: str) -> scheduler.State | None:
        if not read:
            run.engine.save(kept)
        read.append(name)
        return grade(name)

    monkeypatch.setattr(again.engine, "grade", counted)
    again.tick(1100)
    assert read == [kept.run]
    again.tick(1200)
    assert read == [kept.run, kept.run]


@pytest.mark.feature("lab-promotion-grade-only-for-dev-push")
def test_the_first_pass_counts_the_pushes_with_no_branch_before_the_stale_pull_request_grades_and_lists_once(
    tmp_path: Path,
) -> None:
    plans = {head: plan({"lint": (unit(number),)}) for number, head in enumerate((HEAD_A, HEAD_B, HEAD_C), 1)}
    wanted = Wanted()
    state = Listed(fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), Expander(plans), wanted=wanted)
    run = Run(state, state.build(0, Policy()))
    run.push(HEAD_A, lane="old")
    run.push(HEAD_B, lane=HEAD_B, event="pull_request", action="opened")
    run.push(HEAD_C, lane=HEAD_C, event="pull_request", action="opened")
    run.tick(1000)
    _unbranched(run, HEAD_A, "old")
    stale = run.grade(HEAD_B).run
    wanted.heads[REPO] = {HEAD_C, BASE}
    again = Run(state, state.build(0, Policy()))
    actions = again.tick(1100)
    assert actions[-3] == _swept(0, 1, 1)
    assert actions[-2].startswith(f"retired {stale}: ")
    again.tick(1200)
    assert wanted.asked == [REPO]
