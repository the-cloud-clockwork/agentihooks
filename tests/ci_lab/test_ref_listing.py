import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.webhooks import HeadEvent
from scripts.dep_manifest import _git
from tests.ci_lab.scheduler_fixtures import Expander
from tests.ci_lab.test_scheduler import ACTOR, FakeKube, Inbox, Poster, _commit, fake_redis, pull_plan, unit
from tests.ci_lab.test_scheduler import origin as _origin
from tests.ci_lab.test_scheduler_uncarried import ejected, expanding

origin = _origin

CARRIED = ["refs/heads/*", "refs/pull/*/head"]


@dataclass
class Listed(Expander):
    """Expands from given plans and reads the refs of a real repository through the lab's own mirror expander."""

    mirror: scheduler.MirrorExpander | None = None
    expanded: Callable[[str], None] = lambda head: None

    def expand(self, request: GradeRequest) -> scheduler.Plan:
        self.expanded(request.head)
        return super().expand(request)

    def reachable(self, repo: str, head: str) -> bool:
        assert self.mirror is not None
        return self.mirror.reachable(repo, head)


@dataclass
class Remote:
    """A repository, the lab scheduler that grades its heads and every listing git was asked for."""

    repo: Path
    url: str
    expander: Listed
    inbox: Inbox
    engine: scheduler.Scheduler
    answers: list[Any] = field(default_factory=list[Any])
    asked: list[list[str]] = field(default_factory=list[list[str]])

    def branch(self, name: str) -> str:
        """Commit on a new branch off dev, plan its grade and return the head."""
        _git(self.repo, "checkout", "-q", "-b", name, "dev")
        head = _commit(self.repo, {"src/a.py": f"a = '{name}'\n"})
        _git(self.repo, "checkout", "-q", "dev")
        self.expander.plans[head] = pull_plan({"lint": (unit(len(self.expander.plans) + 1),)})
        return head

    def push(self, head: str) -> None:
        event = HeadEvent("pull_request", self.url, head, "b" * 40, ACTOR, "synchronize")
        self.inbox.pending.append(scheduler.Head(event, f"lane-{head}"))

    def graded(self) -> set[str]:
        return {request.head for request in self.expander.seen}


@pytest.fixture
def remote(tmp_path: Path, origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch) -> Remote:
    repo, base, _ = origin
    expander = Listed({base: pull_plan({"lint": (unit(1),)})}, mirror=expanding(tmp_path))
    inbox, poster = Inbox(), Poster()
    ports = scheduler.Ports(inbox, expander, lambda _repo: poster, frozenset[str], FakeKube())
    settings = scheduler.Settings(frozenset({ACTOR}), 0)
    engine = scheduler.Scheduler(fake_redis(), LocalObjects(tmp_path / "objects"), ports, settings)
    made = Remote(repo, f"file://{repo}", expander, inbox, engine)
    run = subprocess.run

    def listing(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if argv[:2] != ["git", "ls-remote"]:
            return run(argv, **kwargs)
        made.asked.append(argv[2:])
        answer = made.answers.pop(0) if made.answers else None
        if isinstance(answer, Exception):
            raise answer
        return run(argv, **kwargs) if answer is None else subprocess.CompletedProcess(argv, 0, answer, "")

    monkeypatch.setattr(subprocess, "run", listing)
    return made


@pytest.mark.feature("lab-release-lists-refs-once")
def test_a_pass_that_starts_carried_landed_and_gone_heads_lists_the_refs_once(
    remote: Remote, origin: tuple[Path, str, str]
) -> None:
    _, landed, head = origin
    first, second = remote.branch("first"), remote.branch("second")
    gone = ejected(remote.repo, head)
    for pushed in (first, second, landed, gone):
        remote.push(pushed)
    actions = remote.engine.tick(1000)
    assert remote.asked == [[remote.url, *CARRIED]]
    assert remote.graded() == {first, second, landed}
    reason = f"no branch or pull request head ref of {remote.url} carries {gone}"
    assert [action for action in actions if action.startswith("retiring ")] == [f"retiring {gone}: {reason}"]


@pytest.mark.feature("lab-release-lists-refs-once")
def test_a_head_pushed_while_a_pass_starts_another_is_seen_by_the_next_pass(remote: Remote) -> None:
    first = remote.branch("first")
    late: list[str] = []

    def push_late(head: str) -> None:
        if head == first:
            late.append(remote.branch("late"))
            remote.push(late[0])

    remote.expander.expanded = push_late
    remote.push(first)
    remote.engine.tick(1000)
    assert remote.graded() == {first}
    assert not [action for action in remote.engine.tick(2000) if action.startswith("retiring ")]
    assert remote.graded() == {first, *late}
    assert remote.asked == [[remote.url, *CARRIED]] * 2


@pytest.mark.feature("lab-release-lists-refs-once")
@pytest.mark.parametrize("answer", ["", subprocess.CalledProcessError(128, ["git", "ls-remote"])])
def test_an_empty_or_refused_listing_retires_no_head_and_the_next_head_lists_again(
    remote: Remote, answer: str | Exception
) -> None:
    heads = [remote.branch("first"), remote.branch("second")]
    for head in heads:
        remote.push(head)
    remote.answers.append(answer)
    actions = remote.engine.tick(1000)
    assert not [action for action in actions if action.startswith("retiring ")]
    assert len([action for action in actions if action.startswith("cannot expand ")]) == 1
    assert len(remote.graded()) == 1
    assert remote.asked == [[remote.url, *CARRIED]] * 2


@pytest.mark.feature("lab-release-lists-refs-once")
def test_a_call_outside_a_release_lists_for_itself(remote: Remote) -> None:
    head = remote.branch("first")
    assert remote.expander.mirror is not None
    assert all(remote.expander.mirror.carried(remote.url, head) for _ in range(2))
    remote.push(head)
    remote.engine.tick(1000)
    assert remote.expander.mirror.carried(remote.url, head)
    assert remote.asked == [[remote.url, *CARRIED]] * 4


@pytest.mark.feature("lab-release-lists-refs-once")
def test_an_empty_listing_outside_a_release_fails_and_never_says_no_ref_carries_the_head(remote: Remote) -> None:
    head = remote.branch("first")
    remote.answers.append("")
    assert remote.expander.mirror is not None
    with pytest.raises(subprocess.CalledProcessError):
        remote.expander.mirror.reachable(remote.url, head)
    assert remote.expander.mirror.reachable(remote.url, head)
