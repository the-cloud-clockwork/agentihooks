import json
from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.units import Priority
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, SLUG, Run, plan, unit
from tests.ci_lab.test_scheduler import lab as lab

FIRST, OTHER, SECOND = fixtures.FIRST_TEST, fixtures.OTHER_TEST, fixtures.SECOND_TEST
SPLIT = [(FIRST,), (OTHER,), (SECOND,)]
JOINED = [(FIRST, OTHER, SECOND)]


def grade(run: Run, number: int, head: str, seconds: dict[str, float], outcome: str = "passed") -> None:
    run.push(head)
    run.tick(number * 1000)
    (grant,) = run.lease()
    run.finish(grant, outcome, {"seconds": 1.0, "durations": seconds})
    run.tick(number * 1000 + 100)
    assert run.lab.client.smembers(scheduler.LIVE) == set()


def lab_run(lab: Callable[..., Run]) -> Run:
    return lab({head: plan({"unit": (unit(number, "test"),)}) for number, head in ((1, HEAD_A), (2, HEAD_B))})


def cut(tmp_path: Path, run: Run, listed: dict[str, float]) -> list[tuple[str, ...]]:
    """Return the members of each unit a promotion head gets, its mutation left out by a head that changes none."""
    (tmp_path / "git").mkdir()
    suite = fixtures._suite(tmp_path / "git", fixtures.DELIVERY["lab"])
    head = fixtures._commit(suite.repo, {".test_durations": json.dumps(listed)})
    expander = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path / "git")
    expander.measured = lambda slug: run.engine.times.of(SLUG)
    return [found.members for found in expander.expand(suite.request(Priority.PROMOTION, head)).gates["unit"]]


@pytest.mark.feature("lab-measured-test-times")
def test_a_test_the_list_lacks_is_cut_by_the_time_the_lab_measured(lab: Callable[..., Run], tmp_path: Path) -> None:
    run = lab_run(lab)
    grade(run, 1, HEAD_A, {FIRST: 45.0, OTHER: 40.0})
    assert cut(tmp_path, run, {SECOND: 1.0}) == SPLIT


@pytest.mark.feature("lab-measured-test-times")
def test_a_measured_time_wins_over_the_listed_one(lab: Callable[..., Run], tmp_path: Path) -> None:
    run = lab_run(lab)
    grade(run, 1, HEAD_A, {FIRST: 1.0, OTHER: 1.0})
    assert cut(tmp_path, run, {FIRST: 40.0, OTHER: 40.0, SECOND: 1.0}) == JOINED


@pytest.mark.feature("lab-measured-test-times")
def test_a_lab_that_measured_nothing_cuts_by_the_list_and_runs_a_test_without_a_time(
    lab: Callable[..., Run], tmp_path: Path
) -> None:
    assert cut(tmp_path, lab_run(lab), {FIRST: 40.0, OTHER: 40.0}) == SPLIT


@pytest.mark.feature("lab-measured-test-times")
def test_the_times_outlive_the_scheduler_that_measured_them(lab: Callable[..., Run]) -> None:
    first = lab_run(lab)
    grade(first, 1, HEAD_A, {FIRST: 40.0})
    grade(first, 2, HEAD_B, {OTHER: 45.0})
    assert lab_run(lab).engine.times.of(SLUG) == {FIRST: 40.0, OTHER: 45.0}


@pytest.mark.feature("lab-measured-test-times")
def test_a_failed_unit_gives_no_time(lab: Callable[..., Run]) -> None:
    run = lab_run(lab)
    grade(run, 1, HEAD_A, {FIRST: 40.0}, "failed")
    assert run.engine.times.of(SLUG) == {}


@pytest.mark.feature("lab-measured-test-times")
@pytest.mark.parametrize(
    ("kept", "newest", "known"),
    [(10.0, 19.0, 10.0), (10.0, 21.0, 21.0), (10.0, 4.0, 4.0), (0.01, 0.2, 0.01), (0.0, 1.0, 1.0)],
)
def test_a_kept_time_moves_only_with_a_time_far_from_it(
    lab: Callable[..., Run], kept: float, newest: float, known: float
) -> None:
    run = lab_run(lab)
    grade(run, 1, HEAD_A, {FIRST: kept})
    grade(run, 2, HEAD_B, {FIRST: newest})
    assert run.engine.times.of(SLUG) == {FIRST: known}


@pytest.mark.feature("lab-measured-test-times")
def test_the_store_holds_the_last_two_saves(lab: Callable[..., Run]) -> None:
    run = lab_run(lab)
    for seconds in (1.0, 10.0, 100.0):
        run.engine.times.note(SLUG, {FIRST: seconds})
        run.engine.times.save(SLUG)
    run.engine.times.save(SLUG)
    assert len(run.lab.objects.keys("lab/times/")) == 2
    assert lab_run(lab).engine.times.of(SLUG) == {FIRST: 100.0}
