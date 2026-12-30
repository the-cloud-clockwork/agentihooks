import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.ci_lab import scheduler, service
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.units import Priority
from tests.ci_lab.test_scheduler import (
    BASE,
    HEAD_A,
    HEAD_B,
    TREE,
    Inbox,
    Lab,
    Run,
    _read,
    fake_redis,
    plan,
    unit,
)
from tests.ci_lab.test_scheduler_quiet_pass import _record
from tests.ci_lab.test_scheduler_retire import MergeGroups, _listing, _origins
from tests.ci_lab.test_scheduler_snapshot import _listening

HEAD_INDEX = "agentihooks-ci:head:"
HEAD_C, HEAD_D = "1" * 40, "2" * 40
OTHERS = [f"{number:040x}" for number in range(1, 21)]
PASSES = range(1000, 2100, 100)


@pytest.fixture
def lab(tmp_path: Path) -> Callable[..., Run]:
    def make(plans: dict[str, scheduler.Plan]) -> Run:
        state = Lab(fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), MergeGroups(plans))
        return Run(state, state.build(0, Policy()))

    return make


def _indexed(run: Run) -> dict[str, set[str]]:
    client = run.lab.client
    return {name.removeprefix(HEAD_INDEX): client.smembers(name) for name in client.keys(f"{HEAD_INDEX}*")}


def _live(run: Run, head: str) -> set[str]:
    live = run.lab.client.smembers(scheduler.LIVE)
    return {grade.run for grade in run.grades() if grade.run in live and grade.head == head}


def _summaries(run: Run, head: str) -> list[dict[str, Any]]:
    grades = [scheduler.summary(grade, run.lab.objects) for grade in run.grades() if grade.head == head]
    return sorted(grades, key=lambda grade: str(grade["run"]))


def _crowded(lab: Callable[..., Run]) -> Run:
    """Two live grades of HEAD_A, a push and a merge group one, among twenty live grades of other commits."""
    plans = {head: plan({"lint": (unit(number),)}) for number, head in enumerate(OTHERS, 2)}
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), **plans})
    run.push(HEAD_A)
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    for head in OTHERS:
        run.push(head, lane=f"branch-{head}")
    for at in PASSES:
        run.tick(at)
    assert run.lab.client.scard(scheduler.LIVE) == len(OTHERS) + 2
    assert len(_live(run, HEAD_A)) == 2
    return run


@pytest.mark.feature("lab-scheduler-grades-reads-one-head")
def test_a_grades_request_for_one_commit_reads_no_live_grade_of_another_commit(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _crowded(lab)
    asked, expected = _live(run, HEAD_A), _summaries(run, HEAD_A)
    sent = _record(run, monkeypatch)
    answered = run.engine.grades_of(HEAD_A)
    read = {grade for _, grade, _ in sent}
    print(f"grades read: {len(read)} of {len(OTHERS) + len(asked)} live, {len(asked)} of the asked commit")
    assert answered == expected
    assert read == asked


@pytest.mark.feature("lab-scheduler-grades-reads-one-head")
def test_the_head_index_holds_exactly_the_live_runs_of_its_head_after_close_forget_and_retire(
    lab: Callable[..., Run],
) -> None:
    item = unit(2)
    run = lab(
        {
            HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1),)}),
            HEAD_B: plan({"lint": (item,)}),
            HEAD_C: plan({"lint": (unit(3),)}),
            HEAD_D: plan({"lint": (unit(4),)}),
        }
    )
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    for head in (HEAD_B, HEAD_C, HEAD_D):
        run.push(head, lane=f"branch-{head}")
    run.tick(1000)
    run.tick(1100)
    live = {head: _live(run, head) for head in (HEAD_A, HEAD_B, HEAD_C, HEAD_D)}
    assert [len(runs) for runs in live.values()] == [1, 1, 1, 1]
    assert _indexed(run) == live
    granted = {grant.job: grant for grant in run.lease(slots=4, ttl_ms=10**6)}
    run.finish(granted[scheduler.job_id(HEAD_B, item)], "passed", {"seconds": 1.0})
    run.tick(1200)
    run.tick(1300)
    assert run.grade(HEAD_B).conclusion == "success"
    assert _indexed(run) == {head: live[head] for head in (HEAD_A, HEAD_C, HEAD_D)}
    run.lab.client.delete(scheduler.GRADES + min(live[HEAD_C]))
    run.tick(1400)
    assert _indexed(run) == {head: live[head] for head in (HEAD_A, HEAD_D)}
    run.engine._forget(min(live[HEAD_D]))
    assert _indexed(run) == {HEAD_A: live[HEAD_A]}
    _listing(run).gone.add(HEAD_A)
    run.tick(1500)
    assert _indexed(run) == {}
    assert _origins(run) == {}


@pytest.mark.feature("lab-scheduler-grades-reads-one-head")
def test_a_live_grade_stored_before_the_index_is_found_after_the_scheduler_starts(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})})
    run.push(HEAD_A)
    run.push(HEAD_B, lane="other")
    run.tick(1000)
    client = run.lab.client
    live = {head: _live(run, head) for head in (HEAD_A, HEAD_B)}
    client.delete(*(HEAD_INDEX + head for head in live))
    client.hdel(scheduler.ORIGINS, *live[HEAD_B])
    restarted = Run(run.lab, run.lab.build(0, Policy()))
    with _listening(restarted, [1100]) as (api, _):
        answers = {head: json.loads(_read(f"{api}/grades/{head}"))["grades"] for head in live}
    assert _indexed(run) == live
    assert answers == {head: _summaries(run, head) for head in live}
    assert [len(grades) for grades in answers.values()] == [1, 1]


@pytest.mark.feature("lab-scheduler-grades-reads-one-head")
def test_the_grades_route_answers_from_a_real_scheduler(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _crowded(lab)
    asked, expected = _live(run, HEAD_A), _summaries(run, HEAD_A)
    routes = service.Routes(Mock(), lambda: None, run.engine.grades_of)
    sent = _record(run, monkeypatch)
    refused = 400, {"error": "a grade lookup names one full commit sha"}
    for name in (HEAD_A[:39], f"{HEAD_A}0", HEAD_A[:-1] + "G", "dev", ""):
        assert routes.respond("GET", f"/grades/{name}", b"", None) == refused
    assert sent == []
    assert routes.respond("GET", f"/grades/{HEAD_A}", b"", None) == (200, {"head": HEAD_A, "grades": expected})
    assert {grade for _, grade, _ in sent} == asked
