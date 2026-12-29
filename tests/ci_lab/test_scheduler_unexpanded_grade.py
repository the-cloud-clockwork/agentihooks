import json
import subprocess
from collections.abc import Callable
from typing import Any

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.digests import GradeInputs, grade_key
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.manifests import FetchUnanswered
from tests.ci_lab.test_scheduler import BASE, HEAD_A, REPO, Run, plan, pull_plan, unit
from tests.ci_lab.test_scheduler import lab as _lab

lab = _lab

REF = "refs/grade/t1"
REMOTE = "https://x-access-token:ghs_secret@github.com/owner/repo"
REFUSED = (
    "CalledProcessError: Command '['git', 'fetch', 'https://***@github.com/owner/repo']' returned non-zero exit "
    "status 128.: fatal: unable to access the remote"
)


def refuse(request: GradeRequest) -> scheduler.Plan:
    raise subprocess.CalledProcessError(128, ["git", "fetch", REMOTE], stderr=b"fatal: unable to access the remote\n")


def pushed(run: Run, event: str = "notice") -> None:
    run.push(HEAD_A, lane="engineer-1", event=event, ref=REF)


def shown(run: Run) -> list[tuple[str, str | None, str | None]]:
    return [(grade["class"], grade["conclusion"], grade.get("error")) for grade in run.engine.grades_of(HEAD_A)]


@pytest.mark.feature("lab-grade-ref-unexpanded-grade")
def test_a_grade_ref_head_whose_mirror_fetch_is_refused_answers_one_failed_grade_naming_the_error(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({})
    monkeypatch.setattr(run.lab.expander, "expand", refuse)
    pushed(run)
    actions = run.tick(1000)
    failed: dict[str, Any] = {
        "run": grade_key(GradeInputs(REPO, HEAD_A, "", "pull_request", "unknown")),
        "repo": REPO,
        "head": HEAD_A,
        "base": BASE,
        "class": "pull_request",
        "lane": "engineer-1",
        "tree": "",
        "grader": "unknown",
        "conclusion": "failure",
        "superseded": False,
        "units": {"total": 0, "final": 0},
        "checks": {scheduler.REQUIRED: {"status": "completed", "conclusion": "failure"}},
        "error": REFUSED,
        "coverage": {
            kind: {"total": 0, "graded": 0, "passed": 0, "failed": 0, "ungraded": 0, "pending": 0}
            for kind in ("static", "test")
        },
        "unit_reports": [],
    }
    assert run.engine.grades_of(HEAD_A) == [failed]
    assert actions[-1] == f"cannot expand {HEAD_A}: {REFUSED.removeprefix('CalledProcessError: ')}"
    assert run.grade(HEAD_A).ref == REF
    assert run.lab.client.smembers(scheduler.LIVE) == set()
    assert run.lab.client.ttl(scheduler.GRADES + failed["run"]) > 0
    assert run.lab.poster.posts == []


@pytest.mark.feature("lab-grade-ref-unexpanded-grade")
def test_a_grade_ref_head_with_five_cut_short_starts_answers_a_failed_grade(lab: Callable[..., Run]) -> None:
    run = lab({}, quiet_ms=500)
    pushed(run)
    run.tick(1000)
    ((name, raw),) = run.lab.client.hgetall(scheduler.WAITING).items()
    run.lab.client.hset(scheduler.WAITING, name, json.dumps({**json.loads(raw), "starts": scheduler.CUT_SHORT_STARTS}))
    run.tick(1600)
    error = f"CutShort: 5 starts of {HEAD_A} in a row were begun and not finished"
    assert shown(run) == [("pull_request", "failure", error)]
    assert run.lab.poster.posts == []


@pytest.mark.feature("lab-grade-ref-unexpanded-grade")
def test_a_grade_ref_head_with_ten_unanswered_fetches_answers_a_failed_grade_only_at_the_tenth(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({})

    def unanswered(request: GradeRequest) -> scheduler.Plan:
        raise FetchUnanswered("GET runs answered 502")

    monkeypatch.setattr(run.lab.expander, "expand", unanswered)
    pushed(run)
    for at in range(1000, 1009):
        run.tick(at)
        assert shown(run) == []
    run.tick(1009)
    fetches = "10 fetches in a row got no answer or a server error, the last: GET runs answered 502"
    assert shown(run) == [("pull_request", "failure", f"FetchRefused: {fetches}")]


@pytest.mark.feature("lab-grade-ref-unexpanded-grade")
def test_the_failed_grade_is_left_out_while_the_head_is_held_again_and_once_its_class_graded_it(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({HEAD_A: pull_plan({"lint": (unit(1),)})}, quiet_ms=500)
    run.cache(unit(1))
    with monkeypatch.context() as patched:
        patched.setattr(run.lab.expander, "expand", refuse)
        pushed(run)
        run.tick(1000)
        run.tick(1600)
        assert shown(run) == [("pull_request", "failure", REFUSED)]
    pushed(run)
    run.tick(2000)
    assert shown(run) == []
    run.tick(2600)
    assert shown(run) == [("pull_request", "success", None)]


@pytest.mark.feature("lab-grade-ref-unexpanded-grade")
@pytest.mark.parametrize(
    ("event", "name", "planned"), [("push", "promotion", plan), ("notice", "pull_request", pull_plan)]
)
def test_a_failed_expansion_shows_beside_the_green_grade_an_earlier_push_of_the_head_got(
    lab: Callable[..., Run],
    monkeypatch: pytest.MonkeyPatch,
    event: str,
    name: str,
    planned: Callable[..., scheduler.Plan],
) -> None:
    run = lab({HEAD_A: planned({"lint": (unit(1),)})})
    run.cache(unit(1))
    run.push(HEAD_A, event=event)
    run.tick(1000)
    monkeypatch.setattr(run.lab.expander, "expand", refuse)
    pushed(run)
    run.tick(2000)
    assert sorted(shown(run), key=lambda grade: str(grade[1])) == [
        ("pull_request", "failure", REFUSED),
        (name, "success", None),
    ]


@pytest.mark.feature("lab-grade-ref-unexpanded-grade")
def test_a_head_that_fails_twice_keeps_one_failed_grade_with_the_last_error(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({})
    pushed(run)
    run.tick(1000)
    assert shown(run) == [("pull_request", "failure", f"KeyError: '{HEAD_A}'")]
    monkeypatch.setattr(run.lab.expander, "expand", refuse)
    pushed(run)
    run.tick(2000)
    assert shown(run) == [("pull_request", "failure", REFUSED)]


@pytest.mark.feature("lab-grade-ref-unexpanded-grade")
def test_a_head_pushed_to_no_grade_ref_that_cannot_expand_posts_its_check_and_answers_no_grade(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({})
    monkeypatch.setattr(run.lab.expander, "expand", refuse)
    run.push(HEAD_A)
    run.tick(1000)
    assert run.lab.poster.moves(HEAD_A, scheduler.REQUIRED) == [("completed", "failure")]
    assert shown(run) == []
