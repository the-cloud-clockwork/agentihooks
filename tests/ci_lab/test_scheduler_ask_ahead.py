"""The lab asks for the test merge of a pull request head while the head waits out its quiet window.

Each scheduler pass asks ahead through a port that reads nothing, wired to the ask of the background resolver, so
the read at the end of the window finds the answer waiting: a head whose ask had answered inside the window starts
on the first pass after it.
"""

from collections.abc import Callable
from concurrent.futures import wait as wait_futures
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from scripts.ci_lab import budget, control, merges, scheduler
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.webhooks import HeadEvent
from tests.ci_lab.test_merges import Clock, Held
from tests.ci_lab.test_scheduler import (
    ACTOR,
    BASE,
    HEAD_A,
    HEAD_B,
    REPO,
    TREE,
    Consumer,
    FakeChecks,
    Run,
    fake_redis,
    unit,
)
from tests.ci_lab.test_scheduler import lab as lab

MERGE = "9" * 40
PARENT = "8" * 40
OTHER = "f" * 40
KEY = ("example/repo", 41, HEAD_A)
WAIT_S = 10.0
QUIET_MS = 1000


def _settle(background: merges.Background) -> None:
    wait_futures([future for _, future in background.resolutions.values()], timeout=WAIT_S)


def _pull(run: Run, head: str, number: int, lane: str = "feature", event: str = "pull_request") -> None:
    happened = HeadEvent(event, REPO, head, BASE, ACTOR, "opened", lane, pull_number=number)
    run.lab.inbox.pending.append(scheduler.Head(happened, lane))


def _quiet(lab: Callable[..., Run], merge: tuple[str, str] | None = (MERGE, PARENT)) -> tuple[Run, Mock, Mock]:
    gates = {"lint": (unit(1),)}
    run = lab({HEAD_A: scheduler.Plan(TREE, BASE, gates, merge_base=PARENT, graded_commit=MERGE)}, quiet_ms=QUIET_MS)
    read, ahead = Mock(return_value=merge), Mock(return_value=None)
    run.engine.ports = replace(run.engine.ports, merges=read, ahead=ahead)
    return run, read, ahead


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_ask_starts_the_resolution_of_a_head_and_reads_nothing() -> None:
    held = Held({KEY: (MERGE, PARENT)})
    background = merges.Background(held, clock=Clock())
    background.ask(*KEY)
    assert list(background.resolutions) == [KEY]
    assert held.started.acquire(timeout=WAIT_S)
    held.release.set()
    _settle(background)
    assert background.read == set()
    assert background(*KEY) == (MERGE, PARENT)
    assert held.asked == [KEY]


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_ask_leaves_a_resolution_that_still_runs_alone() -> None:
    held = Held({KEY: (MERGE, PARENT)})
    background = merges.Background(held, clock=Clock())
    background.ask(*KEY)
    assert KEY in background.resolutions
    running = background.resolutions[KEY]
    assert held.started.acquire(timeout=WAIT_S)
    background.ask(*KEY)
    assert background.resolutions[KEY] is running
    assert not running[1].done()
    held.release.set()
    _settle(background)
    assert held.asked == [KEY]


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_ask_leaves_a_resolution_still_waiting_for_a_thread_alone() -> None:
    second = ("example/repo", 42, HEAD_B)
    held = Held({KEY: (MERGE, PARENT), second: (MERGE, PARENT)})
    background = merges.Background(held, workers=1, clock=Clock())
    background.ask(*KEY)
    background.ask(*second)
    assert list(background.resolutions) == [KEY, second]
    waiting = background.resolutions[second]
    assert held.started.acquire(timeout=WAIT_S)
    background.ask(*second)
    assert background.resolutions[second] is waiting
    assert waiting[0] == []
    assert not waiting[1].done()
    held.release.set()
    _settle(background)
    assert held.asked == [KEY, second]


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_ask_leaves_a_resolution_past_its_bound_to_the_read_of_its_head() -> None:
    held = Held({KEY: (MERGE, PARENT)})
    clock = Clock()
    background = merges.Background(held, clock=clock, bound_s=5.0)
    background.ask(*KEY)
    assert KEY in background.resolutions
    assert held.started.acquire(timeout=WAIT_S)
    clock.now = 5.0
    background.ask(*KEY)
    with pytest.raises(merges.MergeUnanswered, match="did not resolve within 5s"):
        background(*KEY)
    held.release.set()
    assert held.asked == [KEY]


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
@pytest.mark.parametrize(
    "waited",
    [0.0, 29.0, 30.0, 3599.0],
    ids=["at-once", "inside-the-fresh-window", "at-the-fresh-window", "inside-the-kept-window"],
)
def test_ask_leaves_a_found_merge_alone_and_its_head_reads_it_past_the_fresh_window(waited: float) -> None:
    held = Held({KEY: (MERGE, PARENT)})
    clock = Clock()
    background = merges.Background(held, clock=clock, fresh_s=30.0)
    background.ask(*KEY)
    assert KEY in background.resolutions
    found = background.resolutions[KEY]
    held.release.set()
    _settle(background)
    clock.now = waited
    background.ask(*KEY)
    assert background.resolutions[KEY] is found
    assert background(*KEY) == (MERGE, PARENT)
    assert held.asked == [KEY]


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_ask_starts_again_after_an_absent_answer_and_its_head_reads_the_newer_one() -> None:
    held = Held({KEY: None})
    background = merges.Background(held, clock=Clock())
    background.ask(*KEY)
    assert KEY in background.resolutions
    held.release.set()
    _settle(background)
    held.answers[KEY] = (MERGE, PARENT)
    background.ask(*KEY)
    _settle(background)
    assert held.asked == [KEY, KEY]
    assert background(*KEY) == (MERGE, PARENT)
    assert held.asked == [KEY, KEY]


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
@pytest.mark.parametrize(
    "failure",
    [merges.MergeRefused("GET pulls/41 answered 404"), merges.MergeUnanswered("answered 500"), RuntimeError("boom")],
    ids=["refused", "unanswered", "another-error"],
)
def test_ask_starts_again_after_a_failed_resolution_and_its_head_never_reads_the_failure(failure: Exception) -> None:
    held = Held({KEY: failure})
    background = merges.Background(held, clock=Clock())
    background.ask(*KEY)
    assert KEY in background.resolutions
    held.release.set()
    _settle(background)
    held.answers[KEY] = (MERGE, PARENT)
    background.ask(*KEY)
    _settle(background)
    assert held.asked == [KEY, KEY]
    assert background(*KEY) == (MERGE, PARENT)


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_ask_for_one_head_leaves_the_unread_answers_of_other_heads_alone() -> None:
    absent, failed, found = KEY, ("example/repo", 43, HEAD_B), ("example/repo", 44, OTHER)
    held = Held({absent: None, failed: merges.MergeRefused("GET pulls/43 answered 404"), found: (MERGE, PARENT)})
    held.release.set()
    background = merges.Background(held, clock=Clock())
    background.ask(*absent)
    background.ask(*failed)
    assert list(background.resolutions) == [absent, failed]
    _settle(background)
    background.ask(*found)
    _settle(background)
    assert list(background.resolutions) == [absent, failed, found]
    assert background(*absent) is None
    with pytest.raises(merges.MergeRefused, match="answered 404"):
        background(*failed)
    assert sorted(held.asked) == sorted([absent, failed, found])


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_quiet_pull_request_head_is_asked_ahead_once_a_pass_and_the_merges_port_is_not_read(
    lab: Callable[..., Run],
) -> None:
    run, read, ahead = _quiet(lab)
    _pull(run, HEAD_A, 41)
    assert run.tick(1000) == [f"received {HEAD_A} on feature"]
    assert ahead.call_args_list == [call(REPO, 41, HEAD_A)]
    assert run.tick(1500) == []
    assert run.tick(1999) == []
    assert ahead.call_args_list == [call(REPO, 41, HEAD_A)] * 3
    assert read.call_count == 0
    assert run.lab.expander.seen == []
    assert run.lab.client.hlen(scheduler.WAITING) == 1


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_head_whose_quiet_window_ended_is_read_and_asked_ahead_no_more(lab: Callable[..., Run]) -> None:
    run, read, ahead = _quiet(lab)
    _pull(run, HEAD_A, 41)
    run.tick(1000)
    actions = run.tick(2000)
    assert any(action.startswith("grading ") for action in actions)
    assert ahead.call_count == 1
    assert read.call_args_list == [call(REPO, 41, HEAD_A)]
    assert run.grade(HEAD_A).graded_commit == MERGE
    run.tick(2500)
    assert ahead.call_count == 1


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_head_whose_window_restarts_after_an_unmerged_try_is_asked_ahead_again(lab: Callable[..., Run]) -> None:
    run, read, ahead = _quiet(lab, merge=None)
    _pull(run, HEAD_A, 41)
    run.tick(1000)
    actions = run.tick(2000)
    assert any(action.startswith(f"holding {HEAD_A}: GitHub has resolved no merge") for action in actions)
    assert ahead.call_count == 1
    assert run.tick(2500) == []
    assert ahead.call_count == 2
    assert read.call_count == 1


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_quiet_pull_request_head_holds_back_no_ready_head_of_a_less_urgent_class(lab: Callable[..., Run]) -> None:
    gates = {"lint": (unit(1),)}
    run = lab({HEAD_A: scheduler.Plan(TREE, BASE, gates), HEAD_B: scheduler.Plan(TREE, BASE, gates)}, quiet_ms=QUIET_MS)
    ahead = Mock(return_value=None)
    run.engine.ports = replace(run.engine.ports, ahead=ahead)
    run.push(HEAD_B, lane="other")
    run.tick(1000)
    _pull(run, HEAD_A, 41)
    run.tick(1900)
    assert ahead.call_args_list == [call(REPO, 41, HEAD_A)]
    run.tick(2000)
    assert ahead.call_args_list == [call(REPO, 41, HEAD_A)] * 2
    assert [request.head for request in run.lab.expander.seen] == [HEAD_B]


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_quiet_head_behind_as_many_due_heads_as_a_pass_starts_is_still_asked_ahead(lab: Callable[..., Run]) -> None:
    older = [str(number) * 40 for number in range(1, scheduler.STARTS_PER_PASS + 1)]
    plans = {head: scheduler.Plan(TREE, BASE, {"lint": (unit(number),)}) for number, head in enumerate(older, 1)}
    run = lab({**plans, HEAD_A: scheduler.Plan(TREE, BASE, {"lint": (unit(99),)})}, quiet_ms=QUIET_MS)
    ahead = Mock(return_value=None)
    run.engine.ports = replace(run.engine.ports, ahead=ahead)
    for number, head in enumerate(older, 1):
        run.push(head, lane=f"pr-{number}", event="pull_request", action="synchronize")
    run.tick(1000)
    _pull(run, HEAD_A, 41)
    run.tick(1500)
    assert ahead.call_args_list == [call(REPO, 41, HEAD_A)]
    run.tick(2000)
    assert [request.head for request in run.lab.expander.seen] == older
    assert ahead.call_args_list == [call(REPO, 41, HEAD_A)] * 2


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_quiet_head_is_asked_ahead_before_the_pass_looks_at_a_due_head_whose_start_raises(
    lab: Callable[..., Run],
) -> None:
    gates = {"lint": (unit(1),)}
    run = lab({HEAD_A: scheduler.Plan(TREE, BASE, gates), HEAD_B: scheduler.Plan(TREE, BASE, gates)}, quiet_ms=QUIET_MS)
    read, ahead = Mock(side_effect=RuntimeError("the merges port broke")), Mock(return_value=None)
    run.engine.ports = replace(run.engine.ports, merges=read, ahead=ahead)
    _pull(run, HEAD_B, 40, lane="other")
    run.tick(1000)
    _pull(run, HEAD_A, 41)
    run.tick(1500)
    assert ahead.call_args_list == [call(REPO, 40, HEAD_B), call(REPO, 40, HEAD_B), call(REPO, 41, HEAD_A)]
    with pytest.raises(RuntimeError, match="^the merges port broke$"):
        run.tick(2000)
    assert read.call_args_list == [call(REPO, 40, HEAD_B)]
    assert ahead.call_args_list[3:] == [call(REPO, 41, HEAD_A)]


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_quiet_head_that_names_no_pull_request_is_asked_nothing(lab: Callable[..., Run]) -> None:
    run, read, ahead = _quiet(lab)
    run.push(HEAD_A)
    assert run.tick(1000) == [f"received {HEAD_A} on feature"]
    assert run.tick(1500) == []
    assert run.lab.client.hlen(scheduler.WAITING) == 1
    ahead.assert_not_called()
    read.assert_not_called()


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_quiet_plant_head_is_asked_nothing_even_if_it_somehow_carried_a_pull_number(lab: Callable[..., Run]) -> None:
    run, read, ahead = _quiet(lab)
    _pull(run, HEAD_A, 41, lane=HEAD_A, event="plant")
    run.tick(1000)
    assert run.tick(1500) == []
    assert run.lab.client.hlen(scheduler.WAITING) == 1
    ahead.assert_not_called()
    read.assert_not_called()


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
@pytest.mark.parametrize("at", [1500, 2500], ids=["inside-its-window", "past-its-window"])
def test_a_head_of_a_paused_class_is_asked_nothing(lab: Callable[..., Run], at: int) -> None:
    run, read, ahead = _quiet(lab)
    control.pause(run.lab.client, "pull_request", [])
    _pull(run, HEAD_A, 41)
    run.tick(1000)
    assert run.tick(at) == []
    assert run.lab.client.hlen(scheduler.WAITING) == 1
    ahead.assert_not_called()
    read.assert_not_called()


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_quiet_head_a_pause_of_its_class_excepts_is_asked_ahead(lab: Callable[..., Run]) -> None:
    run, read, ahead = _quiet(lab)
    control.pause(run.lab.client, "pull_request", ["feature"])
    _pull(run, HEAD_A, 41)
    run.tick(1000)
    assert ahead.call_args_list == [call(REPO, 41, HEAD_A)]
    read.assert_not_called()


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_hotfix_head_waits_no_window_so_it_is_read_at_once_and_never_asked_ahead(lab: Callable[..., Run]) -> None:
    run, read, ahead = _quiet(lab)
    run.lab.fixes.add(HEAD_A)
    _pull(run, HEAD_A, 41)
    actions = run.tick(1000)
    assert any(action.startswith("grading ") for action in actions)
    assert read.call_args_list == [call(REPO, 41, HEAD_A)]
    ahead.assert_not_called()


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_scheduler_built_with_no_ask_ahead_port_holds_a_quiet_head_as_before(lab: Callable[..., Run]) -> None:
    gates = {"lint": (unit(1),)}
    run = lab({HEAD_A: scheduler.Plan(TREE, BASE, gates, merge_base=PARENT, graded_commit=MERGE)}, quiet_ms=QUIET_MS)
    read = Mock(return_value=(MERGE, PARENT))
    run.engine.ports = replace(run.engine.ports, merges=read)
    assert run.engine.ports.ahead is scheduler.unasked
    _pull(run, HEAD_A, 41)
    run.tick(1000)
    assert run.tick(1500) == []
    read.assert_not_called()
    assert any(action.startswith("grading ") for action in run.tick(2000))
    assert read.call_count == 1


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_head_asked_ahead_starts_on_the_first_pass_after_its_window_with_no_hold(lab: Callable[..., Run]) -> None:
    gates = {"lint": (unit(1),)}
    run = lab({HEAD_A: scheduler.Plan(TREE, BASE, gates, merge_base=PARENT, graded_commit=MERGE)}, quiet_ms=QUIET_MS)
    held = Held({(REPO, 41, HEAD_A): (MERGE, PARENT)})
    clock = Clock()
    background = merges.Background(held, clock=clock, fresh_s=30.0)
    run.engine.ports = replace(run.engine.ports, merges=background, ahead=background.ask)
    _pull(run, HEAD_A, 41)
    run.tick(1000)
    held.release.set()
    _settle(background)
    held.release.clear()
    clock.now = 31.0
    actions = run.tick(2000)
    held.release.set()
    assert not any(action.startswith("holding ") for action in actions)
    assert any(action.startswith("grading ") for action in actions)
    assert run.grade(HEAD_A).graded_commit == MERGE
    assert run.grade(HEAD_A).merge_fallback is False
    assert held.asked == [(REPO, 41, HEAD_A)]


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_a_head_github_had_no_merge_for_at_first_is_asked_again_and_starts_with_no_try_spent(
    lab: Callable[..., Run],
) -> None:
    gates = {"lint": (unit(1),)}
    run = lab({HEAD_A: scheduler.Plan(TREE, BASE, gates, merge_base=PARENT, graded_commit=MERGE)}, quiet_ms=QUIET_MS)
    held = Held({(REPO, 41, HEAD_A): None})
    held.release.set()
    background = merges.Background(held, clock=Clock())
    run.engine.ports = replace(run.engine.ports, merges=background, ahead=background.ask)
    _pull(run, HEAD_A, 41)
    run.tick(1000)
    _settle(background)
    held.answers[(REPO, 41, HEAD_A)] = (MERGE, PARENT)
    assert run.tick(1500) == []
    _settle(background)
    actions = run.tick(2000)
    assert not any(action.startswith("holding ") for action in actions)
    assert run.grade(HEAD_A).graded_commit == MERGE
    assert held.asked == [(REPO, 41, HEAD_A)] * 2


@pytest.mark.feature("lab-asks-a-test-merge-during-the-quiet-window")
def test_build_wires_the_ask_ahead_port_to_the_background_it_reads_merges_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler.MirrorExpander, "trusted", lambda self, repo: frozenset({repo}))
    monkeypatch.setattr(scheduler.MirrorExpander, "retries", lambda self, repo: Policy())
    monkeypatch.setattr(scheduler, "Checks", FakeChecks)
    environ = {
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MIRROR_STORE: str(tmp_path / "stores"),
        scheduler.REPOSITORY: "repository",
        scheduler.IMAGE: "image",
    }
    client = fake_redis()
    spending = budget.Budget(client, lambda: 0, budget.Policy(100.0, {}))
    built = scheduler.build(environ, client, LocalObjects(tmp_path / "objects"), Consumer([]), spending)
    assert isinstance(built.ports.merges, merges.Background)
    assert built.ports.ahead == built.ports.merges.ask
