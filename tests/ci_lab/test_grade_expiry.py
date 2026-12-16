from collections.abc import Callable
from dataclasses import replace

import pytest

from scripts.ci_lab import audit, evidence, grade_expiry, reconciliation, scheduler
from scripts.ci_lab.retry import Policy
from tests.ci_lab.test_audit_runtime import HEAD, RUN, Harness
from tests.ci_lab.test_audit_runtime import harness as harness
from tests.ci_lab.test_scheduler import BASE, HEAD_A, HEAD_B, REPO, TREE, Run, plan, unit
from tests.ci_lab.test_scheduler import lab as lab

HEAD_C = "f" * 40


def _ttl(run: Run, name: str) -> int:
    return int(run.lab.client.ttl(scheduler.GRADES + name))


def _expiring(ttl: int) -> bool:
    return grade_expiry.CLOSED_S - 5 < ttl <= grade_expiry.CLOSED_S


def _restarted(run: Run) -> Run:
    return Run(run.lab, run.lab.build(0, Policy()))


@pytest.mark.feature("lab-grade-expiry")
def test_a_closed_grade_outlives_reconciliation_freshness_by_a_day() -> None:
    assert grade_expiry.CLOSED_S == 2 * 24 * 60 * 60
    assert grade_expiry.CLOSED_S * 1000 > reconciliation.FRESH_MS


@pytest.mark.feature("lab-grade-expiry")
def test_a_closed_grade_expires_and_a_live_grade_never_does_until_it_closes(lab: Callable[..., Run]) -> None:
    cached, uncached = unit(1), unit(2)
    run = lab({HEAD_A: plan({"lint": (cached,)}), HEAD_B: plan({"lint": (uncached,)})})
    run.cache(cached)
    run.push(HEAD_A)
    run.push(HEAD_B, lane="other")
    run.tick(1000)
    closed, live = run.grade(HEAD_A), run.grade(HEAD_B)
    assert closed.conclusion == "success" and live.conclusion == ""
    assert _expiring(_ttl(run, closed.run))
    assert _ttl(run, live.run) == -1
    for grant in run.lease():
        run.finish(grant, "passed", {})
    run.tick(1100)
    assert run.grade(HEAD_B).conclusion == "success"
    assert _expiring(_ttl(run, live.run))


@pytest.mark.feature("lab-grade-expiry")
def test_a_closed_grade_written_again_takes_a_fresh_expiry(lab: Callable[..., Run]) -> None:
    cached = unit(1)
    run = lab({HEAD_A: plan({"lint": (cached,)})})
    run.cache(cached)
    run.push(HEAD_A)
    run.tick(1000)
    closed = run.grade(HEAD_A)
    run.lab.client.expire(scheduler.GRADES + closed.run, 60)
    run.engine.save(replace(closed, superseded=True))
    assert _expiring(_ttl(run, closed.run))


@pytest.mark.feature("lab-grade-expiry")
def test_a_grade_replaced_by_a_new_frame_expires_once_out_of_the_live_set(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = scheduler.frame(scheduler.Priority.PULL_REQUEST, TREE, BASE, {"lint": (unit(1),)}, plant=False)
    run = lab({HEAD_A: first})
    request = scheduler.GradeRequest(REPO, HEAD_A, BASE, scheduler.Priority.PULL_REQUEST, "trusted", False)
    run.engine._start(request, "feature", "", 1000, name="", tries=0)
    run.tick(1000)
    old = run.grade(HEAD_A)
    assert _ttl(run, old.run) == -1
    monkeypatch.setattr(scheduler, "PULL_REQUIRED", (*scheduler.PULL_REQUIRED, "release-job"))
    run.lab.expander.plans[HEAD_A] = scheduler.frame(
        scheduler.Priority.PULL_REQUEST, TREE, BASE, {"lint": (unit(1),), "release-job": (unit(2),)}, plant=False
    )
    run.tick(2000)
    retired = run.engine.grade(old.run)
    assert retired is not None and retired.superseded and retired.conclusion == ""
    assert not run.lab.client.sismember(scheduler.LIVE, old.run)
    assert _expiring(_ttl(run, old.run))
    assert _ttl(run, f"{old.run}-2000") == -1


def _legacy(run: Run) -> None:
    for name in run.lab.client.keys(scheduler.GRADES + "*"):
        run.lab.client.persist(name)
    run.lab.client.delete(grade_expiry.DONE)


@pytest.mark.feature("lab-grade-expiry")
def test_the_backfill_expires_the_closed_grades_its_markers_name_and_leaves_live_ones(
    lab: Callable[..., Run],
) -> None:
    first, second, uncached = unit(1), unit(2), unit(3)
    run = lab(
        {HEAD_A: plan({"lint": (first,)}), HEAD_B: plan({"lint": (second,)}), HEAD_C: plan({"lint": (uncached,)})}
    )
    run.cache(first)
    run.cache(second)
    run.push(HEAD_A)
    run.push(HEAD_B, lane="second")
    run.push(HEAD_C, lane="third")
    run.tick(1000)
    live = run.grade(HEAD_C)
    run.lab.objects.write_once(evidence.head_prefix(HEAD_C) + live.run, b"")
    _legacy(run)
    restarted = _restarted(run)
    actions = restarted.tick(2000)
    assert "expired 2 of 3 closed grades, 0 left" in actions
    assert _expiring(_ttl(restarted, run.grade(HEAD_A).run))
    assert _expiring(_ttl(restarted, run.grade(HEAD_B).run))
    assert _ttl(restarted, live.run) == -1
    assert restarted.lab.client.exists(grade_expiry.DONE)


@pytest.mark.feature("lab-grade-expiry")
def test_the_backfill_works_in_batches_and_a_finished_backfill_never_lists_again(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = unit(1), unit(2)
    run = lab({HEAD_A: plan({"lint": (first,)}), HEAD_B: plan({"lint": (second,)})})
    run.cache(first)
    run.cache(second)
    run.push(HEAD_A)
    run.push(HEAD_B, lane="second")
    run.tick(1000)
    _legacy(run)
    monkeypatch.setattr(grade_expiry, "PER_PASS", 1)
    restarted = _restarted(run)
    assert "expired 1 of 1 closed grades, 1 left" in restarted.tick(2000)
    assert not restarted.lab.client.exists(grade_expiry.DONE)
    assert "expired 1 of 1 closed grades, 0 left" in restarted.tick(2100)
    assert restarted.lab.client.exists(grade_expiry.DONE)
    assert all(_expiring(_ttl(restarted, grade.run)) for grade in restarted.grades())
    listed: list[str] = []
    monkeypatch.setattr(run.lab.objects, "keys", lambda prefix: listed.append(prefix) or [])
    _restarted(run).tick(3000)
    assert evidence.HEADS not in listed


@pytest.mark.feature("lab-grade-expiry")
def test_the_backfill_expires_nothing_and_says_nothing_when_no_closed_grade_lacks_an_expiry(
    lab: Callable[..., Run],
) -> None:
    cached = unit(1)
    run = lab({HEAD_A: plan({"lint": (cached,)})})
    run.cache(cached)
    run.push(HEAD_A)
    run.tick(1000)
    run.lab.client.delete(grade_expiry.DONE)
    actions = _restarted(run).tick(2000)
    assert not any(action.startswith("expired ") for action in actions)
    assert run.lab.client.exists(grade_expiry.DONE)


@pytest.mark.feature("lab-grade-expiry")
def test_the_backfill_expires_the_frame_replaced_grade_a_suffixed_marker_names(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = scheduler.frame(scheduler.Priority.PULL_REQUEST, TREE, BASE, {"lint": (unit(1),)}, plant=False)
    run = lab({HEAD_A: first})
    request = scheduler.GradeRequest(REPO, HEAD_A, BASE, scheduler.Priority.PULL_REQUEST, "trusted", False)
    run.engine._start(request, "feature", "", 1000, name="", tries=0)
    run.tick(1000)
    old = run.grade(HEAD_A)
    monkeypatch.setattr(scheduler, "PULL_REQUIRED", (*scheduler.PULL_REQUIRED, "release-job"))
    run.lab.expander.plans[HEAD_A] = scheduler.frame(
        scheduler.Priority.PULL_REQUEST, TREE, BASE, {"lint": (unit(1),), "release-job": (unit(2),)}, plant=False
    )
    run.tick(2000)
    replacement = f"{old.run}-2000"
    assert run.lab.objects.keys(evidence.head_prefix(HEAD_A)) == []
    run.lab.objects.write_once(evidence.head_prefix(HEAD_A) + replacement, b"")
    _legacy(run)
    _restarted(run).tick(3000)
    assert _expiring(_ttl(run, old.run))
    assert run.lab.client.sismember(scheduler.LIVE, replacement)
    assert _ttl(run, replacement) == -1


@pytest.mark.feature("lab-grade-expiry")
def test_the_grades_of_a_head_name_a_closed_grade_whose_state_expired(lab: Callable[..., Run]) -> None:
    cached = unit(1)
    run = lab({HEAD_A: plan({"lint": (cached,)}), HEAD_B: plan({"lint": (unit(2),)})})
    run.cache(cached)
    run.push(HEAD_A)
    run.push(HEAD_B, lane="other")
    run.tick(1000)
    closed, live = run.grade(HEAD_A), run.grade(HEAD_B)
    run.lab.client.delete(scheduler.GRADES + closed.run)
    assert run.engine.grades_of(HEAD_A) == [{"run": closed.run, "head": HEAD_A, "expired": True}]
    (open_grade,) = run.engine.grades_of(HEAD_B)
    assert open_grade["run"] == live.run and "expired" not in open_grade
    assert run.engine.grades_of(HEAD_C) == []


@pytest.mark.feature("lab-grade-expiry")
def test_an_expired_grade_is_left_out_while_its_head_waits_to_be_graded_again(lab: Callable[..., Run]) -> None:
    cached = unit(1)
    run = lab({HEAD_A: plan({"lint": (cached,)})}, quiet_ms=500)
    run.cache(cached)
    run.push(HEAD_A)
    run.tick(1000)
    run.tick(1500)
    closed = run.grade(HEAD_A)
    assert closed.conclusion == "success"
    run.lab.client.delete(scheduler.GRADES + closed.run)
    assert run.engine.grades_of(HEAD_A) == [{"run": closed.run, "head": HEAD_A, "expired": True}]
    run.push(HEAD_A)
    run.tick(3000)
    assert run.lab.client.hlen(scheduler.WAITING) == 1
    assert run.engine.grades_of(HEAD_A) == []
    run.tick(3500)
    (regraded,) = run.engine.grades_of(HEAD_A)
    assert regraded["run"] == closed.run and "expired" not in regraded


@pytest.mark.feature("lab-grade-expiry")
def test_an_audit_regrade_is_stored_with_the_closed_grade_expiry(harness: Harness) -> None:
    lab = harness.lab()
    lab.snapshot()
    lab.grade(lab.suite(HEAD), audit.Priority.PROMOTION)
    lab.publish("success")
    assert grade_expiry.CLOSED_S - 5 < harness.client.ttl(scheduler.GRADES + RUN) <= grade_expiry.CLOSED_S
