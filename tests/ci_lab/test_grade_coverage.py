from collections.abc import Callable
from dataclasses import replace

import pytest

from scripts.ci_lab import checks, outcomes, scheduler
from tests.ci_lab.test_grades_port import _asked
from tests.ci_lab.test_scheduler import HEAD_A, Run, pull_plan, unit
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
