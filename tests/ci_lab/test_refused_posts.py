"""Tests for a finished check run GitHub refuses: an invalid answer closes the grade with its verdict and the refusal
text, and a server error keeps the grade live until GitHub takes the check."""

from collections.abc import Callable

import pytest
import requests

from scripts.ci_lab import scheduler
from scripts.ci_lab.checks import Checks
from tests.ci_lab.test_invalid_posts import HOLD_MS, LINT, LOGGED, REASON, GitHub, answer
from tests.ci_lab.test_scheduler import HEAD_A, SLUG, FixtureToken, Run, plan, restarted, unit
from tests.ci_lab.test_scheduler import lab as _lab

lab = _lab


@pytest.mark.feature("lab-invalid-finished-check-closes-grade")
@pytest.mark.parametrize(("passed", "verdict"), [(True, "success"), (False, "failure")])
@pytest.mark.parametrize("check", ["lint", scheduler.REQUIRED])
def test_a_finished_check_refused_as_invalid_closes_the_grade_with_its_verdict_and_the_refusal(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, check: str, passed: bool, verdict: str
) -> None:
    github = GitHub(answer(422, REASON), f"lab-shadow/{check}")
    monkeypatch.setattr(requests, "request", github)
    run = restarted(lab({HEAD_A: plan({"lint": (unit(1),)})}), Checks(SLUG, FixtureToken()))
    run.cache(unit(1), passed)
    run.push(HEAD_A)
    actions = run.tick(1000)
    grade = run.grade(HEAD_A)
    refusal = f"POST check-runs answered 422: {LOGGED}"
    assert grade.conclusion == verdict
    assert f"completed {grade.run} {verdict}" in actions
    assert f"refused {check} completed on {HEAD_A} for good: {refusal}" in actions
    assert run.lab.client.smembers(scheduler.LIVE) == set()
    assert grade.refused_checks == {check: {"conclusion": verdict, "reason": refusal}}
    assert scheduler.summary(grade)["refused_checks"] == grade.refused_checks
    assert check not in grade.posted
    assert [run.tick(1000 + HOLD_MS * count) for count in (1, 2)] == [[], []]
    assert sorted(github.sent) == [(LINT, "completed"), (f"lab-shadow/{scheduler.REQUIRED}", "completed")]


@pytest.mark.feature("lab-invalid-finished-check-closes-grade")
def test_a_finished_check_refused_while_other_units_run_is_not_sent_again_by_a_restarted_scheduler(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    github = GitHub(answer(422, REASON))
    monkeypatch.setattr(requests, "request", github)
    run = restarted(lab({HEAD_A: plan({"lint": (unit(1),), "units": (unit(2),)})}), Checks(SLUG, FixtureToken()))
    run.cache(unit(1))
    run.push(HEAD_A)
    run.tick(1000)
    assert run.grade(HEAD_A).conclusion == ""
    run = restarted(run, Checks(SLUG, FixtureToken()))
    run.finish(run.lease(ttl_ms=10 * HOLD_MS)[0], "passed", {})
    run.tick(1001)
    grade = run.grade(HEAD_A)
    assert [status for name, status in github.sent if name == LINT] == ["completed"]
    assert grade.conclusion == "success"
    assert run.lab.client.smembers(scheduler.LIVE) == set()
    assert list(grade.refused_checks) == ["lint"]


@pytest.mark.feature("lab-invalid-finished-check-closes-grade")
def test_a_finished_check_a_server_error_refuses_keeps_the_grade_live_until_github_takes_it(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    github = GitHub(answer(500, "Server Error"))
    monkeypatch.setattr(requests, "request", github)
    run = restarted(lab({HEAD_A: plan({"lint": (unit(1),)})}), Checks(SLUG, FixtureToken()))
    run.cache(unit(1))
    run.push(HEAD_A)
    for count in range(2):
        run.tick(1000 + HOLD_MS * count)
        grade = run.grade(HEAD_A)
        assert grade.conclusion == ""
        assert run.lab.client.smembers(scheduler.LIVE) == {grade.run}
        assert grade.refused_checks == {}
    github.refusal = answer(201)
    actions = run.tick(1000 + 2 * HOLD_MS)
    closed = run.grade(HEAD_A)
    assert f"completed {closed.run} success" in actions
    assert [status for name, status in github.sent if name == LINT] == ["completed"] * 3
    assert "refused_checks" not in scheduler.summary(closed)
