from collections.abc import Callable
from dataclasses import replace
from unittest.mock import patch

import pytest

from scripts.ci_lab import checks, outcomes, scheduler
from scripts.ci_lab.objects import grade_prefix
from scripts.ci_lab.retry import Policy
from tests.ci_lab.test_grades_port import _asked
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Run, pull_plan, unit
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_scheduler_snapshot import _listening

lab = _lab


@pytest.mark.feature("lab-grade-link-with-units")
def test_static_green_and_units_ungraded_are_distinct_on_the_head_check(lab: Callable[..., Run]) -> None:
    static = unit(1)
    planned = replace(pull_plan({"lint": (static,)}), ungraded={"unit": False})
    run = lab({HEAD_A: planned})
    run.cache(static)
    run.push(HEAD_A, event="pull_request", action="synchronize")
    with _listening(run, [1000]) as (_, metrics):
        base = metrics.removesuffix("/metrics")
        run.engine.settings = replace(run.engine.settings, reports=base)
        run.tick(1000)
        state = run.grade(HEAD_A)
        shown = run.engine._output(state, scheduler.REQUIRED, "completed")
        text = checks.render(shown)["summary"]
        assert "Static checks: 1 of 1 units graded; 1 passed, 0 failed" in text
        assert "Unit tests: ungraded (no units)" in text
        assert shown.details == f"{base}/grades/{HEAD_A}"
        status, response = _asked("GET", shown.details)
        assert status == 200
        assert isinstance(response, dict)
        [grade] = response["grades"]
        assert grade["coverage"]["static"]["graded"] == 1
        assert grade["coverage"]["test"]["graded"] == 0
        assert grade["conclusion"] == state.conclusion == "success"
        assert grade["checks"][scheduler.REQUIRED]["conclusion"] == "success"


@pytest.mark.feature("lab-grade-link-with-units")
@pytest.mark.parametrize("outcome", [outcomes.PASSED, outcomes.FAILED, outcomes.CANNOT_RUN, outcomes.MISSING_MANIFEST])
def test_the_whole_grade_links_the_report_or_record_of_each_test_unit(lab: Callable[..., Run], outcome: str) -> None:
    test = unit(2, "test")
    run = lab({HEAD_A: scheduler.Plan("tree", "grader", {"unit": (test,)})})
    run.push(HEAD_A)
    run.tick(1000)
    [grant] = run.lease()
    report = {"passed": outcome == outcomes.PASSED} if outcome != outcomes.CANNOT_RUN else None
    run.finish(grant, outcome, report)
    run.tick(1100)
    with _listening(run, [1100]) as (_, metrics):
        base = metrics.removesuffix("/metrics")
        status, response = _asked("GET", f"{base}/grades/{HEAD_A}")
        assert status == 200
        assert isinstance(response, dict)
        [grade] = response["grades"]
        [linked] = grade["unit_reports"]
        assert linked["kind"] == "test"
        assert linked["key"] == test.key
        assert linked["outcome"] == outcome
        status, stored = _asked("GET", base + linked["url"])
        assert status == 200
        assert isinstance(stored, dict)
        if outcome in outcomes.UNSTORED:
            assert stored["outcome"] == outcome
        else:
            assert stored["report"] == report
        coverage = grade["coverage"]["test"]
        assert coverage["graded"] == int(outcome != outcomes.CANNOT_RUN)
        assert coverage["ungraded"] == int(outcome == outcomes.CANNOT_RUN)
        assert coverage["failed"] == int(outcome in (outcomes.FAILED, outcomes.MISSING_MANIFEST))


@pytest.mark.feature("lab-grade-link-with-units")
def test_a_pending_test_unit_is_not_reported_as_graded(lab: Callable[..., Run]) -> None:
    test = unit(3, "test")
    run = lab({HEAD_A: scheduler.Plan("tree", "grader", {"unit": (test,)})})
    run.push(HEAD_A)
    run.tick(1000)
    shown = run.engine.grades_of(HEAD_A)[0]
    assert shown["coverage"]["test"]["graded"] == 0
    assert shown["coverage"]["test"]["pending"] == 1
    assert shown["unit_reports"] == []


@pytest.mark.feature("lab-closed-grade-keeps-reports")
@pytest.mark.parametrize("superseded", [False, True])
@pytest.mark.parametrize("outcome", [outcomes.FAILED, outcomes.CANNOT_RUN])
def test_a_retained_closed_grade_keeps_its_failed_or_lost_unit_link(
    lab: Callable[..., Run], superseded: bool, outcome: str
) -> None:
    failed, pending = unit(4, "test"), unit(5, "test")
    units = (failed, pending) if superseded else (failed,)
    run = lab(
        {
            HEAD_A: scheduler.Plan("tree", "grader", {"unit": units}),
            HEAD_B: scheduler.Plan("other", "grader", {"unit": (pending,)}),
        }
    )
    run.push(HEAD_A)
    run.tick(1000)
    [grant] = run.lease()
    assert grant.unit == failed
    report = {"passed": False, "seconds": 1.0} if outcome == outcomes.FAILED else None
    run.finish(grant, outcome, report)
    run.tick(1100)
    if superseded:
        run.push(HEAD_B)
        run.tick(1200)
    closed = run.grade(HEAD_A)
    assert closed.conclusion
    assert closed.superseded == superseded
    assert closed.run not in run.lab.client.smembers(scheduler.LIVE)
    run.engine = run.lab.build(0, Policy())
    with _listening(run, [1200]) as (_, metrics):
        base = metrics.removesuffix("/metrics")
        status, response = _asked("GET", f"{base}/grades/{HEAD_A}")
        assert status == 200
        assert isinstance(response, dict)
        [grade] = response["grades"]
        [linked] = grade["unit_reports"]
        assert linked["kind"] == "test"
        assert linked["key"] == failed.key
        assert linked["outcome"] == outcome
        status, stored = _asked("GET", base + linked["url"])
        assert status == 200
        assert isinstance(stored, dict)
        if outcome == outcomes.FAILED:
            assert stored["report"] == report
        else:
            assert stored["outcome"] == outcome


@pytest.mark.feature("lab-closed-grade-keeps-reports")
def test_an_open_grade_lists_unit_records_once_without_reading_reports(lab: Callable[..., Run]) -> None:
    failed, pending = unit(6, "test"), unit(7, "test")
    run = lab({HEAD_A: scheduler.Plan("tree", "grader", {"unit": (failed, pending)})})
    run.push(HEAD_A)
    run.tick(1000)
    [grant] = run.lease()
    run.finish(grant, outcomes.FAILED, {"passed": False})
    run.tick(1100)
    state = run.grade(HEAD_A)
    assert not state.conclusion
    objects = run.lab.objects
    with (
        patch.object(objects, "keys", wraps=objects.keys) as listed,
        patch.object(objects, "read", side_effect=AssertionError("grade lookup read a report")),
    ):
        shown = scheduler.summary(state, objects)
    listed.assert_called_once_with(f"{grade_prefix(state.run)}units/")
    assert [linked["key"] for linked in shown["unit_reports"]] == [failed.key]
