"""A head of dev whose full gate ended green keeps its place on the dev lane of the CI lab until it is graded whole,
however many gate runs name other heads meanwhile; a head whose gate ended red still gives its place away."""

from collections.abc import Callable
from dataclasses import replace

import pytest

from scripts.ci_lab import gate_runs, scheduler
from scripts.ci_lab.inbox import BusInbox
from scripts.ci_lab.webhooks import HeadEvent
from tests.ci_lab.test_checks_beside import Recorder
from tests.ci_lab.test_gate_head import ON_DEV, PICKED, Titled, recorded, titled
from tests.ci_lab.test_scheduler import BASE, HEAD_A, HEAD_B, REPO, Consumer, Delivery, Run, plan, unit
from tests.ci_lab.test_scheduler_push_lane import HEAD_C, _emptied, _gated, _on_dev, _pushed
from tests.ci_lab.test_scheduler_push_lane import lab as lab
from tests.ci_lab.test_scheduler_shadow import completed_check

HEAD_D, HEAD_E = "f" * 40, "1" * 40
READY = "Promotion ready"


def _ended(run: Run, head: str, conclusion: str = "success", at: int = 5) -> None:
    """Hand the lab the last check of the gate run of a head, which GitHub skips once a gate it needs is red, twice, as
    the bus does when a pass ends before it stored what it read."""
    check = Delivery(replace(completed_check(READY, conclusion, head=head, repo=REPO), time=at))
    run.lab.inbox.pending.extend(BusInbox(Consumer([check, check])).heads())


def _busy(lab: Callable[..., Run]) -> Run:
    """A lab that grades one dev head while four newer pushes came in."""
    heads = (HEAD_A, HEAD_B, HEAD_C, HEAD_D, HEAD_E)
    run = lab({head: plan({"lint": (unit(number),)}) for number, head in enumerate(heads, start=1)})
    for number, head in enumerate(heads):
        _pushed(run, head)
        run.tick(1000 + number)
    assert _on_dev(run) == [HEAD_A]
    return run


def _drained(run: Run) -> list[str]:
    """The heads graded on dev once every unit passed, no two of them at one time."""
    for at in range(2000, 2600, 100):
        open_heads = {job.split(":")[0] for job in run.engine.queue.pending()}
        assert len(open_heads & set(_on_dev(run))) <= 1
        _emptied(run, at)
    assert run.lab.client.hgetall(scheduler.WAITING) == {}
    return _on_dev(run)


@pytest.mark.feature("lab-green-gate-head-graded-whole")
def test_a_head_whose_gate_ended_green_is_graded_whole_though_two_later_gate_runs_named_other_heads(
    lab: Callable[..., Run],
) -> None:
    run = _busy(lab)
    _gated(run, HEAD_B)
    run.tick(1100)
    _gated(run, HEAD_C)
    run.tick(1200)
    _ended(run, HEAD_B)
    run.tick(1300)
    _gated(run, HEAD_D)
    run.tick(1400)
    assert _drained(run) == [HEAD_A, HEAD_B, HEAD_D, HEAD_E]


@pytest.mark.feature("lab-green-gate-head-graded-whole")
def test_a_head_whose_gate_ended_red_gives_its_place_to_a_later_gate_run(lab: Callable[..., Run]) -> None:
    run = _busy(lab)
    _gated(run, HEAD_B)
    run.tick(1100)
    _ended(run, HEAD_B, "skipped")
    run.tick(1200)
    _gated(run, HEAD_C)
    run.tick(1300)
    assert _drained(run) == [HEAD_A, HEAD_C, HEAD_E]


@pytest.mark.feature("lab-green-gate-head-graded-whole")
def test_heads_whose_gates_ended_green_are_graded_one_at_a_time_in_the_order_their_gates_ended(
    lab: Callable[..., Run],
) -> None:
    run = _busy(lab)
    for at, head in enumerate((HEAD_D, HEAD_B, HEAD_C)):
        _gated(run, head)
        _ended(run, head, at=at)
        run.tick(1100 + at)
    assert _drained(run) == [HEAD_A, HEAD_D, HEAD_B, HEAD_C, HEAD_E]


@pytest.mark.feature("lab-green-gate-head-graded-whole")
def test_a_green_head_with_a_whole_grade_and_one_the_lab_saw_no_push_of_ask_for_no_grade(
    lab: Callable[..., Run],
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})})
    _pushed(run, HEAD_A)
    run.tick(1000)
    _ended(run, HEAD_A)
    _ended(run, HEAD_B)
    assert not [action for action in run.tick(1100) if "received" in action]
    assert _drained(run) == [HEAD_A]


@pytest.mark.feature("lab-green-gate-head-graded-whole")
def test_a_green_end_an_untrusted_actor_sent_keeps_no_place(lab: Callable[..., Run]) -> None:
    run = _busy(lab)
    ended = HeadEvent("gate", REPO, HEAD_B, BASE, "stranger", "green")
    run.lab.inbox.pending.append(scheduler.Head(ended, f"gate/{HEAD_B}", "", 5))
    assert f"untrusted stranger head {HEAD_B}" in run.tick(1100)
    assert _drained(run) == [HEAD_A, HEAD_E]


@pytest.mark.feature("lab-green-gate-head-graded-whole")
def test_a_push_read_in_one_pass_behind_a_green_end_is_graded(lab: Callable[..., Run]) -> None:
    run = lab({head: plan({"lint": (unit(number),)}) for number, head in enumerate((HEAD_A, HEAD_B), start=1)})
    _pushed(run, HEAD_A)
    run.tick(1000)
    _ended(run, HEAD_A)
    _pushed(run, HEAD_B)
    run.tick(1100)
    assert _drained(run) == [HEAD_A, HEAD_B]


@pytest.mark.feature("lab-green-gate-head-graded-whole")
def test_the_green_end_of_a_gate_is_read_in_the_pass_on_the_commit_its_run_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    title = f"Tests of {PICKED} since {'c' * 40}"
    titled(monkeypatch, Titled({"event": gate_runs.DISPATCHED, "display_title": title, "head_sha": HEAD_A}))
    recorder = Recorder()
    recorder.released.set()
    found = BusInbox(Consumer([recorded(name=READY, **ON_DEV)]), observe=recorder, beside=True).heads()
    assert [(head.event.event, head.event.head) for head in found] == [("gate", PICKED)]
    assert recorder.seen == [(READY, True)]
