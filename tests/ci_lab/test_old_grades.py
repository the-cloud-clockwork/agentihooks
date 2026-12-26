"""A restarted lab scheduler reads its new heads first and looks at its old grades after the work of each pass.

The old grades are those live before the first pass. No more than `old_grades.PER_PASS` of them are looked at in one
pass, or a tenth of them when that is more, so every one is looked at once within ten passes.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, REPO, Expander, Inbox, Run, fake_redis, plan, unit
from tests.ci_lab.test_scheduler_stale_heads import Listed, Wanted

Stored = Callable[[int], tuple[Run, Wanted, list[str]]]


@pytest.fixture
def stored(tmp_path: Path) -> Stored:
    """Store live pull request grades of the given number of heads, and return a restarted scheduler that has run no
    pass, its listing port and the heads."""

    def make(count: int) -> tuple[Run, Wanted, list[str]]:
        heads = [f"{number:040x}" for number in range(1, count + 1)]
        plans = {head: plan({"lint": (unit(number),)}) for number, head in enumerate([HEAD_A, HEAD_B, *heads], 1)}
        wanted = Wanted()
        state = Listed(fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), Expander(plans), wanted=wanted)
        run = Run(state, state.build(0, Policy()))
        for head in heads:
            run.push(head, lane=f"pull-{head}", event="pull_request", action="opened")
        for number in range(count // scheduler.STARTS_PER_PASS + 1):
            run.tick(1000 + number)
        assert {grade.head for grade in run.grades()} == set(heads)
        assert wanted.asked == []
        return Run(state, state.build(0, Policy())), wanted, heads

    return make


def _retired(actions: list[str]) -> list[str]:
    return [action.split()[1].rstrip(":") for action in actions if action.startswith("retired ")]


@pytest.mark.feature("lab-first-pass-reads-new-heads-first")
def test_the_first_pass_reads_new_heads_before_any_old_grade_and_lists_the_wanted_heads_last(
    stored: Stored, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, wanted, heads = stored(1)
    wanted.heads[REPO] = set(heads)
    run.push(HEAD_A, lane="dev")
    order: list[str] = []
    inbox, document, listing = run.lab.inbox.heads, scheduler.stored_grade, wanted.__call__

    def read_heads() -> list[scheduler.Head]:
        order.append("new heads")
        return inbox()

    def read_document(client: object, key: str) -> object:
        order.append("grade")
        return document(client, key)

    def list_wanted(repo: str) -> frozenset[str]:
        order.append("wanted heads")
        return listing(repo)

    monkeypatch.setattr(run.lab.inbox, "heads", read_heads)
    monkeypatch.setattr(scheduler, "stored_grade", read_document)
    run.engine.ports = scheduler.replace(run.engine.ports, wanted=list_wanted)
    run.tick(2000)
    assert (order[0], order[-1]) == ("new heads", "wanted heads")
    assert order.count("wanted heads") == 1
    assert {grade.head for grade in run.grades()} == {HEAD_A, *heads}


@pytest.mark.feature("lab-first-pass-reads-new-heads-first")
def test_the_old_grades_are_taken_eight_a_pass_and_none_twice(stored: Stored) -> None:
    run, _, heads = stored(20)
    runs = {grade.run for grade in run.grades()}
    passes = [_retired(run.tick(2000 + number)) for number in range(5)]
    assert [len(taken) for taken in passes] == [8, 8, 4, 0, 0]
    assert sorted(name for taken in passes for name in taken) == sorted(runs)
    assert len(runs) == len(heads)
    assert run.grades() == []
    assert run.engine.queue.pending() == []


@pytest.mark.feature("lab-first-pass-reads-new-heads-first")
def test_more_old_grades_than_ten_small_parts_hold_are_through_in_ten_passes(
    stored: Stored, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _, heads = stored(23)
    monkeypatch.setattr("scripts.ci_lab.old_grades.PER_PASS", 1)
    passes = [_retired(run.tick(2000 + number)) for number in range(11)]
    assert [len(taken) for taken in passes] == [3, 3, 3, 2, 2, 2, 2, 2, 2, 2, 0]
    assert len({name for taken in passes for name in taken}) == len(heads)


@pytest.mark.feature("lab-first-pass-reads-new-heads-first")
def test_a_grade_the_first_pass_started_is_no_old_grade(stored: Stored) -> None:
    run, wanted, heads = stored(1)
    wanted.heads[REPO] = set(heads)
    run.push(HEAD_A, lane="new", event="pull_request", action="opened")
    run.tick(2000)
    run.tick(2001)
    assert {grade.head for grade in run.grades()} == {HEAD_A, *heads}
    assert wanted.asked == [REPO]


@pytest.mark.feature("lab-first-pass-reads-new-heads-first")
def test_a_head_wanted_again_before_its_part_keeps_its_grade(stored: Stored) -> None:
    run, wanted, heads = stored(9)
    run.tick(2000)
    [left] = [grade.head for grade in run.grades()]
    assert left in heads
    wanted.heads[REPO] = {left}
    run.tick(2001)
    run.tick(2002)
    assert [grade.head for grade in run.grades()] == [left]
    assert wanted.asked == [REPO, REPO]
