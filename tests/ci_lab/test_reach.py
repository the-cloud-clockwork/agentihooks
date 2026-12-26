import threading
from collections.abc import Callable
from concurrent.futures import Future, wait
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from scripts.ci_lab import reach, scheduler
from scripts.ci_lab.manifests import FetchPending
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, REPO, Consumer, Run, fake_redis, plan, unit
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_scheduler import origin as _origin
from tests.ci_lab.test_scheduler_uncarried import expanding

lab = _lab
origin = _origin
QUIET_MS = 1000
WAIT_S = 20.0


@dataclass
class Refs:
    """The refs of a repository: whether they carry a head, answered once released, and the threads that asked."""

    carried: bool = True
    error: Exception | None = None
    released: threading.Event = field(default_factory=threading.Event)
    asked: list[tuple[str, bool]] = field(default_factory=list[tuple[str, bool]])

    def __call__(self, repo: str, head: str) -> bool:
        self.asked.append((head, threading.current_thread() is threading.main_thread()))
        if threading.current_thread() is not threading.main_thread():
            self.released.wait(WAIT_S)
        if self.error is not None:
            raise self.error
        return self.carried


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def settle(answers: reach.Reach) -> None:
    futures: list[Future[bool]] = [future for _, future in answers.answers.values()]
    assert not wait(futures, WAIT_S).not_done


@pytest.fixture
def quiet(lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch) -> tuple[Run, Refs]:
    gates = {"lint": (unit(1),)}
    run = lab({HEAD_A: plan(gates), HEAD_B: plan(gates)}, quiet_ms=QUIET_MS)
    refs = Refs()
    monkeypatch.setattr(run.lab.expander, "carried", refs)
    monkeypatch.setattr(run.lab.expander, "reachable", refs)
    run.engine.reach = reach.Reach(beside=True)
    return run, refs


@pytest.mark.feature("lab-asks-reach-during-the-quiet-window")
def test_a_new_commit_is_taken_in_while_the_refs_of_an_earlier_head_are_still_listed(quiet: tuple[Run, Refs]) -> None:
    run, refs = quiet
    run.push(HEAD_A, lane="slow")
    run.tick(1000)
    run.push(HEAD_B, lane="new")
    actions = run.tick(2000)
    assert f"received {HEAD_B} on new" in actions
    assert any(action.startswith(f"holding {HEAD_A}: ") for action in actions)
    refs.released.set()
    settle(run.engine.reach)
    assert any(action.startswith("grading ") for action in run.tick(2100))
    assert not any(on_pass for _, on_pass in refs.asked)


@pytest.mark.feature("lab-asks-reach-during-the-quiet-window")
def test_heads_asked_during_their_window_are_each_graded_once_with_no_listing_in_the_pass(
    quiet: tuple[Run, Refs],
) -> None:
    run, refs = quiet
    refs.released.set()
    run.push(HEAD_A, lane="one")
    run.push(HEAD_B, lane="two")
    run.tick(1000)
    settle(run.engine.reach)
    graded = [action for at in (2000, 2100, 2200) for action in run.tick(at) if action.startswith("grading ")]
    assert len(graded) == 2
    assert sorted(grade.head for grade in run.grades()) == sorted([HEAD_A, HEAD_B])
    assert sorted(refs.asked) == sorted([(HEAD_A, False), (HEAD_B, False)])


@pytest.mark.feature("lab-asks-reach-during-the-quiet-window")
@pytest.mark.parametrize("error", [None, OSError("no route")])
def test_a_head_the_refs_did_not_carry_yet_or_that_git_failed_on_is_asked_again_in_the_pass(
    quiet: tuple[Run, Refs], error: Exception | None
) -> None:
    run, refs = quiet
    refs.carried, refs.error = False, error
    refs.released.set()
    run.push(HEAD_A)
    run.tick(1000)
    settle(run.engine.reach)
    refs.carried, refs.error = True, None
    assert any(action.startswith("grading ") for action in run.tick(2000))
    assert refs.asked == [(HEAD_A, False), (HEAD_A, True)]


@pytest.mark.feature("lab-asks-reach-during-the-quiet-window")
def test_a_hotfix_head_waits_no_window_and_is_listed_in_the_pass_that_takes_it_in(quiet: tuple[Run, Refs]) -> None:
    run, refs = quiet
    run.lab.fixes.add(HEAD_A)
    run.push(HEAD_A)
    assert any(action.startswith("grading ") for action in run.tick(1000))
    assert refs.asked == [(HEAD_A, True)]


@pytest.mark.feature("lab-asks-reach-during-the-quiet-window")
def test_a_yes_answers_until_it_is_old_and_a_later_ask_lists_the_refs_again() -> None:
    clock, refs = Clock(), Refs()
    refs.released.set()
    answers = reach.Reach(beside=True, clock=clock, fresh_s=300.0)
    answers.ask(REPO, HEAD_A, refs)
    settle(answers)
    clock.now = 299.0
    answers.ask(REPO, HEAD_A, refs)
    assert answers(REPO, HEAD_A, refs)
    assert refs.asked == [(HEAD_A, False)]
    clock.now = 300.0
    assert answers(REPO, HEAD_A, refs)
    assert refs.asked == [(HEAD_A, False), (HEAD_A, True)]
    answers.ask(REPO, HEAD_A, refs)
    settle(answers)
    assert refs.asked[2:] == [(HEAD_A, False)]


@pytest.mark.feature("lab-asks-reach-during-the-quiet-window")
def test_answers_no_head_reads_are_forgotten_once_old_and_a_running_one_is_kept() -> None:
    clock, done, running = Clock(), Refs(), Refs()
    done.released.set()
    answers = reach.Reach(beside=True, clock=clock, fresh_s=300.0)
    answers.ask(REPO, HEAD_A, done)
    settle(answers)
    answers.ask(REPO, HEAD_B, running)
    clock.now = 301.0
    answers.ask(REPO, "c" * 40, done)
    assert set(answers.answers) == {(REPO, HEAD_B), (REPO, "c" * 40)}
    with pytest.raises(FetchPending, match=HEAD_B):
        answers(REPO, HEAD_B, running)
    running.released.set()


@pytest.mark.feature("lab-asks-reach-during-the-quiet-window")
def test_a_scheduler_not_set_beside_asks_in_the_pass_alone() -> None:
    refs = Refs()
    answers = reach.Reach()
    answers.ask(REPO, HEAD_A, refs)
    assert refs.asked == []
    assert answers(REPO, HEAD_A, refs)
    assert refs.asked == [(HEAD_A, True)]


@pytest.mark.feature("lab-asks-reach-during-the-quiet-window")
def test_the_service_asks_beside_its_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler.MirrorExpander, "trusted", lambda self, repo: frozenset({repo}))
    monkeypatch.setattr(scheduler.MirrorExpander, "retries", lambda self, repo: Policy())
    environ = {
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MIRROR_STORE: str(tmp_path / "stores"),
        scheduler.REPOSITORY: "repository",
        scheduler.IMAGE: "image",
    }
    built = scheduler.build(environ, fake_redis(), LocalObjects(tmp_path / "objects"), Consumer([]))
    assert built.reach.beside


@pytest.mark.feature("lab-asks-reach-during-the-quiet-window")
def test_the_listing_beside_the_pass_fetches_nothing_into_the_mirror_the_pass_uses(
    tmp_path: Path, origin: tuple[Path, str, str]
) -> None:
    repo, base, head = origin
    expander = expanding(tmp_path)
    assert expander.carried(f"file://{repo}", head)
    assert not expander.carried(f"file://{repo}", base)
    assert not expander.root.exists()
    assert expander.reachable(f"file://{repo}", base)
