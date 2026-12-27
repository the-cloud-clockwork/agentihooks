import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.ci_lab import measured_times, scheduler
from scripts.ci_lab.units import Priority
from scripts.feature_checks import lab_measured_times
from scripts.swarm import fresh_proof
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.test_scheduler import BASE, HEAD_A, HEAD_B, SLUG, TREE, Run, plan, unit
from tests.ci_lab.test_scheduler import lab as lab

FIRST, OTHER, SECOND = fixtures.FIRST_TEST, fixtures.OTHER_TEST, fixtures.SECOND_TEST
SPLIT = [(FIRST,), (OTHER,), (SECOND,)]
JOINED = [(FIRST, OTHER, SECOND)]
COPIES = "lab/cut-times/"
DAY_NS = 86_400 * 10**9
Expand = Callable[[], scheduler.Plan]


def grade(run: Run, number: int, head: str, seconds: dict[str, float], outcome: str = "passed") -> None:
    run.push(head)
    run.tick(number * 1000)
    (grant,) = run.lease()
    run.finish(grant, outcome, {"seconds": 1.0, "durations": seconds})
    run.tick(number * 1000 + 100)
    assert run.lab.client.smembers(scheduler.LIVE) == set()


def lab_run(lab: Callable[..., Run]) -> Run:
    return lab({head: plan({"unit": (unit(number, "test"),)}) for number, head in ((1, HEAD_A), (2, HEAD_B))})


def expanded(tmp_path: Path, measured: Callable[[str], measured_times.CutTimes], listed: dict[str, float]) -> Expand:
    """Return what plans a promotion head, its mutation left out by a head that changes none."""
    (tmp_path / "git").mkdir()
    suite = fixtures._suite(tmp_path / "git", fixtures.DELIVERY["lab"])
    head = fixtures._commit(suite.repo, {".test_durations": json.dumps(listed)})
    expander = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path / "git")
    expander.measured = measured
    return lambda: expander.expand(suite.request(Priority.PROMOTION, head))


def members(found: scheduler.Plan) -> list[tuple[str, ...]]:
    return [each.members for each in found.gates["unit"]]


def cut(tmp_path: Path, run: Run, listed: dict[str, float]) -> list[tuple[str, ...]]:
    """Return the members of each unit a promotion head gets."""
    return members(expanded(tmp_path, lambda slug: run.engine.times.cut(SLUG), listed)())


@pytest.mark.feature("lab-measured-test-times")
def test_a_test_the_list_lacks_is_cut_by_the_time_the_lab_measured(lab: Callable[..., Run], tmp_path: Path) -> None:
    run = lab_run(lab)
    grade(run, 1, HEAD_A, {FIRST: 45.0, OTHER: 40.0})
    assert cut(tmp_path, run, {SECOND: 1.0}) == SPLIT


@pytest.mark.feature("lab-measured-test-times")
def test_a_measured_time_wins_over_the_listed_one(lab: Callable[..., Run], tmp_path: Path) -> None:
    run = lab_run(lab)
    grade(run, 1, HEAD_A, {FIRST: 1.0, OTHER: 1.0})
    assert cut(tmp_path, run, {FIRST: 45.0, OTHER: 40.0, SECOND: 1.0}) == JOINED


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
def test_a_test_of_an_xdist_group_is_kept_by_its_node_id(lab: Callable[..., Run]) -> None:
    run = lab_run(lab)
    grade(run, 1, HEAD_A, {f"{FIRST}@store": 40.0})
    assert run.engine.times.of(SLUG) == {FIRST: 40.0}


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


@pytest.mark.feature("lab-measured-test-times")
def test_the_registered_check_fails_once_every_time_moves_or_none_is_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["lab-measured-times-kept"]
    assert check is lab_measured_times.kept
    assert check()

    with monkeypatch.context() as patched:
        patched.setattr(measured_times, "_moved", lambda kept, newest: True)
        assert not check()

    monkeypatch.setattr(measured_times.MeasuredTimes, "save", lambda self, slug: None)
    assert not check()


@pytest.mark.feature("lab-grade-names-its-times")
def test_a_plan_names_the_times_it_was_cut_with_and_they_cut_it_again_after_they_moved(
    lab: Callable[..., Run], tmp_path: Path
) -> None:
    run = lab_run(lab)
    times, store = run.engine.times, run.lab.objects
    times.note(SLUG, {FIRST: 45.0, OTHER: 40.0, SECOND: 1.0})
    named: list[str] = []
    expand = expanded(
        tmp_path,
        lambda slug: measured_times.copied(store, named[0]) if named else times.cut(SLUG),
        {},
    )
    first = expand()
    assert members(first) == SPLIT and first.times.startswith(COPIES)

    times.note(SLUG, {FIRST: 1.0, OTHER: 1.0})
    times.save(SLUG)
    moved = expand()
    assert members(moved) == JOINED and moved.times != first.times

    named.append(first.times)
    assert expand() == first


@pytest.mark.feature("lab-grade-names-its-times")
def test_times_that_did_not_move_get_no_second_copy(lab: Callable[..., Run]) -> None:
    run = lab_run(lab)
    times = run.engine.times
    empty = times.cut(SLUG)
    assert empty.seconds == {} and measured_times.copied(run.lab.objects, empty.copy) == empty
    times.note(SLUG, {FIRST: 10.0})
    first = times.cut(SLUG).copy
    times.note(SLUG, {FIRST: 11.0})
    assert times.cut(SLUG).copy == first
    assert run.lab.objects.keys(COPIES) == [empty.copy, first]


@pytest.mark.feature("lab-grade-names-its-times")
def test_a_new_scheduler_names_the_times_it_read_and_not_the_last_copy(lab: Callable[..., Run]) -> None:
    run = lab_run(lab)
    times = run.engine.times
    times.note(SLUG, {FIRST: 10.0})
    times.save(SLUG)
    times.note(SLUG, {FIRST: 40.0})
    unsaved = times.cut(SLUG)
    later = lab_run(lab).engine.times.cut(SLUG)
    assert later.copy != unsaved.copy
    assert measured_times.copied(run.lab.objects, later.copy).seconds == {FIRST: 10.0}
    assert measured_times.copied(run.lab.objects, unsaved.copy).seconds == {FIRST: 40.0}


@pytest.mark.feature("lab-grade-names-its-times")
def test_a_copy_leaves_three_days_after_the_next_one_took_its_place(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab_run(lab)
    now = [DAY_NS]
    monkeypatch.setattr(measured_times.time, "time_ns", lambda: now[0])
    copies: list[str] = []

    def cut_at(day: int, seconds: float) -> None:
        now[0] = day * DAY_NS
        run.engine.times.note(SLUG, {FIRST: seconds})
        copies.append(run.engine.times.cut(SLUG).copy)

    cut_at(1, 1.0)
    cut_at(10, 10.0)
    assert run.lab.objects.keys(COPIES) == copies
    cut_at(13, 100.0)
    assert run.lab.objects.keys(COPIES) == copies
    cut_at(14, 1000.0)
    assert run.lab.objects.keys(COPIES) == copies[1:]


@pytest.mark.feature("lab-grade-names-its-times")
def test_a_stored_grade_names_the_times_of_its_plan_and_one_stored_before_names_none(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: replace(plan({"unit": (unit(1, "test"),)}), times="copy")})
    run.push(HEAD_A)
    run.tick(1000)
    state = run.grade(HEAD_A)
    assert state.times == "copy"
    stored = dict(run.lab.client.hgetall(scheduler.GRADES + state.run))
    del stored["times"]
    assert scheduler.parse_grade(stored).times == ""


@pytest.mark.feature("lab-grade-names-its-times")
def test_a_push_grade_names_the_times_that_cut_the_units_it_holds(lab: Callable[..., Run]) -> None:
    queued = scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1, "test"),)})
    pushed = plan({"unit": (unit(2, "test"),)})
    run = lab({HEAD_A: replace(queued, times="queue copy"), HEAD_B: replace(pushed, times="push copy")})
    run.push(HEAD_A, lane="gh-readonly-queue/dev/pr-1", event="merge_group", action="checks_requested")
    run.tick(1000)
    run.finish(run.lease()[0], "passed", {})
    run.tick(1100)
    run.push(HEAD_B, lane="dev")
    run.tick(1200)
    assert run.grade(HEAD_B).gates["unit"] == run.grade(HEAD_A).gates["unit"]
    assert run.grade(HEAD_B).times == "queue copy"


@pytest.mark.feature("lab-grade-names-its-times")
def test_the_registered_check_fails_once_a_grade_has_no_copy_of_its_own_times(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["lab-grade-times-readable"]
    assert check is lab_measured_times.readable
    assert check()
    monkeypatch.setattr(measured_times, "_moved", lambda kept, newest: False)
    assert not check()
