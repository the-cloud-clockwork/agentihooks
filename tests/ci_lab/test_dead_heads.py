"""A running lab scheduler lets the waiting work of heads that end no branch go within minutes.

A push of an agent reaches the lab as a head with no branch, so a newer push of the same branch supersedes nothing.
Every few minutes the scheduler lists the wanted heads beside its pass and later passes retire the grades of the others.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.webhooks import DEV_REF
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, REPO, Expander, Inbox, Run, fake_redis, plan, unit
from tests.ci_lab.test_scheduler_stale_heads import Listed, Wanted

HEAD_C = "f" * 40
START, EARLY, FIRST_ROUND, SECOND_ROUND = 1_000, 100_000, 200_000, 400_000
PATIENCE_S = 10.0

Lab = Callable[..., tuple[Run, Wanted]]


@dataclass
class Slow(Wanted):
    asking: Event = field(default_factory=Event)
    answer: Event = field(default_factory=Event)

    def __call__(self, repo: str, looked: frozenset[str]) -> frozenset[str]:
        self.asking.set()
        assert self.answer.wait(PATIENCE_S)
        return super().__call__(repo, looked)


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    def make(plans: dict[str, scheduler.Plan], wanted: Wanted | None = None) -> tuple[Run, Wanted]:
        port = wanted or Wanted()
        state = Listed(fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), Expander(plans), wanted=port)
        return Run(state, state.build(0, Policy())), port

    return make


def _pushed(run: Run, *heads: str) -> None:
    for head in heads:
        run.push(head, lane=head, event="notice")


def _until(run: Run, at: int, said: tuple[str, ...] = ("listed ", "cannot list ")) -> list[str]:
    """Run passes at one time until one says what the round listed, and return what that pass did."""
    until = time.monotonic() + PATIENCE_S
    while time.monotonic() < until:
        actions = run.tick(at)
        if any(action.startswith(said) for action in actions):
            return actions
        time.sleep(0.01)
    raise AssertionError(f"no pass at {at} looked at the live grades again")


def _heads(run: Run) -> set[str]:
    return {grade.head for grade in run.grades()}


def _retired(actions: list[str]) -> int:
    return sum(action.startswith("retired ") for action in actions)


@pytest.mark.feature("lab-dead-heads-go-within-minutes")
def test_a_replaced_and_a_deleted_head_lose_their_waiting_units_and_the_live_branch_keeps_its_own(lab: Lab) -> None:
    replaced, live, deleted = unit(1), unit(2), unit(3)
    run, wanted = lab(
        {
            HEAD_A: plan({"lint": (replaced,)}),
            HEAD_B: plan({"lint": (live,)}),
            HEAD_C: plan({"lint": (deleted,)}),
        }
    )
    _pushed(run, HEAD_A, HEAD_C)
    run.tick(START)
    _pushed(run, HEAD_B)
    run.tick(START + 100)
    wanted.heads[REPO] = {HEAD_B}
    run.tick(EARLY)
    assert _heads(run) == {HEAD_A, HEAD_B, HEAD_C}
    assert wanted.asked == []
    _until(run, FIRST_ROUND)
    assert _heads(run) == {HEAD_B}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, live)]
    assert wanted.asked == [REPO]
    assert wanted.looked == [frozenset({HEAD_A, HEAD_B, HEAD_C})]


@pytest.mark.feature("lab-dead-heads-go-within-minutes")
def test_a_running_unit_of_a_dead_head_ends(lab: Lab) -> None:
    run, _ = lab({HEAD_A: plan({"lint": (unit(1), unit(2))})})
    _pushed(run, HEAD_A)
    run.tick(START)
    [grant] = run.lease(ttl_ms=SECOND_ROUND)
    assert len(run.engine.queue.pending()) == 1
    _until(run, FIRST_ROUND)
    assert run.engine.queue.pending() == []
    assert run.engine.queue.leased() == [grant.job]
    run.finish(grant, "passed")


@pytest.mark.feature("lab-dead-heads-go-within-minutes")
def test_a_dev_head_and_a_gate_head_keep_their_grades(lab: Lab) -> None:
    run, wanted = lab({head: plan({"lint": (unit(n),)}) for n, head in enumerate((HEAD_A, HEAD_B, HEAD_C), 1)})
    run.push(HEAD_A, lane="dev")
    run.push(HEAD_B, lane=HEAD_B, event="notice", ref=DEV_REF)
    _pushed(run, HEAD_C)
    run.tick(START)
    assert _heads(run) == {HEAD_A, HEAD_B, HEAD_C}
    _until(run, FIRST_ROUND)
    assert _heads(run) == {HEAD_A, HEAD_B}
    assert wanted.looked == [frozenset({HEAD_C})]


@pytest.mark.feature("lab-dead-heads-go-within-minutes")
def test_a_failed_listing_retires_nothing_and_the_next_round_asks_again(lab: Lab) -> None:
    item, error = unit(1), OSError("github is down")
    run, wanted = lab({HEAD_A: plan({"lint": (item,)})})
    _pushed(run, HEAD_A)
    run.tick(START)
    wanted.failing[REPO] = error
    assert f"cannot list the wanted heads of {REPO}: {error}" in _until(run, FIRST_ROUND)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]
    wanted.failing.clear()
    _until(run, SECOND_ROUND)
    assert _heads(run) == set()
    assert run.engine.queue.pending() == []
    assert wanted.asked == [REPO, REPO]


@pytest.mark.feature("lab-dead-heads-go-within-minutes")
def test_a_slow_listing_holds_no_pass_and_never_judges_a_head_that_came_after_it_began(lab: Lab) -> None:
    slow, late = Slow(), unit(2)
    run, _ = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (late,)})}, slow)
    _pushed(run, HEAD_A)
    run.tick(START)
    run.tick(FIRST_ROUND)
    assert slow.asking.wait(PATIENCE_S)
    _pushed(run, HEAD_B)
    run.tick(FIRST_ROUND + 1)
    assert _heads(run) == {HEAD_A, HEAD_B}
    slow.answer.set()
    _until(run, FIRST_ROUND + 2)
    assert _heads(run) == {HEAD_B}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, late)]


@pytest.mark.feature("lab-dead-heads-go-within-minutes")
@pytest.mark.parametrize(("count", "retired"), [(5, [2, 2, 1, 0]), (10, [4, 4, 2, 0])])
def test_the_dead_heads_of_one_listing_go_in_three_passes(lab: Lab, count: int, retired: list[int]) -> None:
    heads = [f"{number:040x}" for number in range(1, count + 1)]
    run, wanted = lab({head: plan({"lint": (unit(number),)}) for number, head in enumerate(heads, 1)})
    _pushed(run, *heads)
    for number in range(count):
        run.tick(START + number)
    assert _heads(run) == set(heads)
    passes = [_until(run, FIRST_ROUND), *(run.tick(FIRST_ROUND + number) for number in range(1, 4))]
    assert [_retired(actions) for actions in passes] == retired
    assert wanted.asked == [REPO]


@pytest.mark.feature("lab-dead-heads-go-within-minutes")
def test_a_listing_that_ends_in_an_unforeseen_error_judges_no_grade_by_the_heads_of_the_round_before(lab: Lab) -> None:
    run, wanted = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})})
    _pushed(run, HEAD_A)
    run.tick(START)
    wanted.heads[REPO] = {HEAD_A}
    _until(run, FIRST_ROUND)
    _pushed(run, HEAD_B)
    run.tick(FIRST_ROUND + 1)
    wanted.failing[REPO] = RuntimeError("no such answer")
    with pytest.raises(RuntimeError, match="no such answer"):
        _until(run, SECOND_ROUND)
    run.tick(SECOND_ROUND + 1)
    assert _heads(run) == {HEAD_A, HEAD_B}
