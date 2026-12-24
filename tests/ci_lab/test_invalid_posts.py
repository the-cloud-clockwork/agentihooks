"""Tests for a check run post GitHub answers as invalid: its reason is logged once and the same body is never sent
again, while a server error or a timeout is sent again after each hold."""

from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest
import requests

from scripts.ci_lab import checks, scheduler
from scripts.ci_lab.checks import Checks, Dispatches, Output, PostRefused
from tests.ci_lab.test_scheduler import HEAD_A, SLUG, FixtureToken, Run, plan, restarted, unit
from tests.ci_lab.test_scheduler import lab as _lab

lab = _lab
HOLD_MS = 60_000
REASON = '{"message": "Invalid request.",\n "errors": ["Only 65535 characters are allowed; 220193 were supplied."]}'
LOGGED = " ".join(REASON.split())
LINT = "lab-shadow/lint"
OUTPUT = Output("1 unit", "Grading", (), "run-7", "b" * 40, "https://lab.example/grades/run-7")
CHANGED = Output("1 unit", "Graded", (), "run-7", "b" * 40, "https://lab.example/grades/run-7")


def answer(status: int, text: str = "") -> Mock:
    return Mock(status_code=status, headers={}, text=text, json=Mock(return_value={"id": 7}))


class GitHub:
    def __init__(self, refusal: Mock | Exception, refused: str = LINT) -> None:
        self.refusal = refusal
        self.refused = refused
        self.sent: list[tuple[str, str]] = []

    def __call__(self, method: str, url: str, **options: Any) -> Mock:
        name, status = options["json"].get("name", url), options["json"]["status"]
        self.sent.append((name, status))
        if name != self.refused:
            return answer(201)
        if isinstance(self.refusal, Exception):
            raise self.refusal
        return self.refusal


def graded(lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, refusal: Mock | Exception) -> tuple[Run, GitHub]:
    github = GitHub(refusal)
    monkeypatch.setattr(requests, "request", github)
    run = restarted(lab({HEAD_A: plan({"lint": (unit(1),)})}), Checks(SLUG, FixtureToken()))
    run.push(HEAD_A)
    return run, github


@pytest.mark.feature("lab-invalid-check-post-is-final")
def test_an_invalid_answer_is_posted_once_and_its_reason_logged_once_while_the_other_check_posts(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, github = graded(lab, monkeypatch, answer(422, REASON))
    passes = [run.tick(1000 + HOLD_MS * count) for count in range(4)]
    logged = [action for actions in passes for action in actions if LOGGED in action]
    refusal = f"POST check-runs answered 422: {LOGGED}"
    assert logged == [f"refused lint queued on {HEAD_A} until its body changes: {refusal}"]
    assert logged[0] in passes[0]
    assert passes[1:] == [[], [], []]
    assert [status for name, status in github.sent if name == LINT] == ["queued"]
    assert run.grade(HEAD_A).posted == {scheduler.REQUIRED: ["queued", None]}


@pytest.mark.feature("lab-invalid-check-post-is-final")
def test_a_check_refused_as_invalid_is_sent_again_once_its_body_changes(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, github = graded(lab, monkeypatch, answer(422, REASON))
    run.tick(1000)
    github.refusal = answer(201)
    assert run.tick(1000 + HOLD_MS) == []
    run.lease(ttl_ms=10 * HOLD_MS)
    assert f"posted lint in_progress on {HEAD_A}" in run.tick(1000 + 2 * HOLD_MS)
    assert [status for name, status in github.sent if name == LINT] == ["queued", "in_progress"]


@pytest.mark.feature("lab-invalid-check-post-is-final")
@pytest.mark.parametrize(
    "refusal",
    [
        pytest.param(answer(500, "Server Error"), id="server-error"),
        pytest.param(requests.Timeout("read timed out"), id="timeout"),
    ],
)
def test_a_server_error_or_a_timeout_is_posted_again_after_each_hold(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, refusal: Mock | Exception
) -> None:
    run, github = graded(lab, monkeypatch, refusal)
    passes = [run.tick(1000 + HOLD_MS * count) for count in range(3)]
    held = f"held lint queued on {HEAD_A} for a later pass: "
    assert [sum(action.startswith(held) for action in actions) for actions in passes] == [1, 1, 1]
    assert github.sent == [(LINT, "queued")] * 3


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
    run.tick(1000 + HOLD_MS)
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
    assert f"completed {grade.run} success" in run.tick(1000 + 2 * HOLD_MS)
    assert [status for name, status in github.sent if name == LINT] == ["completed"] * 3
    assert "refused_checks" not in scheduler.summary(run.grade(HEAD_A))


@pytest.mark.feature("lab-invalid-check-post-is-final")
@pytest.mark.parametrize(("poster", "accepted"), [(Checks, 201), (Dispatches, 204)])
def test_each_poster_sends_an_invalid_body_once_and_a_changed_one_again(
    monkeypatch: pytest.MonkeyPatch, poster: type[Checks] | type[Dispatches], accepted: int
) -> None:
    request = Mock(side_effect=[answer(422, REASON), answer(accepted)])
    monkeypatch.setattr(requests, "request", request)
    posts = poster("example/repo", FixtureToken())
    repeats: list[bool] = []
    for _ in range(3):
        with pytest.raises(PostRefused, match="answered 422: ") as refused:
            posts.post(HEAD_A, "lint", "completed", "success", OUTPUT, False)
        assert isinstance(refused.value, checks.PostInvalid)
        assert str(refused.value).endswith(LOGGED)
        repeats.append(refused.value.repeated)
    assert repeats == [False, True, True]
    assert request.call_count == 1
    posts.post(HEAD_A, "lint", "completed", "success", CHANGED, False)
    assert request.call_count == 2
    assert posts.status((HEAD_A, "lab/lint", "run-7")) == "completed"
