"""A start of the lab scheduler keeps the grades of pushed branches that have no pull request."""

import shutil
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
import requests

from scripts.ci_lab import scheduler, stale_heads
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.webhooks import HeadEvent
from scripts.dep_manifest import _git
from tests.ci_lab.test_scheduler import ACTOR, BASE, Consumer, FakeKube, Run, _commit, fake_redis, plan, unit
from tests.ci_lab.test_scheduler import origin as _origin
from tests.ci_lab.test_scheduler_stale_heads import Token, _answer, _github, _restarted
from tests.ci_lab.test_scheduler_stale_heads import lab as _lab

lab = _lab
origin = _origin


@pytest.fixture
def wanted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> stale_heads.OpenHeads:
    monkeypatch.setattr(scheduler.MirrorExpander, "trusted", lambda self, repo: frozenset({repo}))
    monkeypatch.setattr(scheduler.MirrorExpander, "retries", lambda self, repo: Policy())
    monkeypatch.setattr(scheduler, "worker_pods", lambda environ: FakeKube())
    monkeypatch.setattr(requests, "get", _github(lambda url: _answer(url, []), []))
    environ = {
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MIRROR_STORE: str(tmp_path / "stores"),
        scheduler.REPOSITORY: "repository",
    }
    built = scheduler.build(environ, fake_redis(), LocalObjects(tmp_path / "built"), Consumer([]))
    port = built.ports.wanted
    assert isinstance(port, stale_heads.OpenHeads)
    port.auth = Token
    return port


def _branch(repo: Path, name: str, text: str) -> str:
    _git(repo, "checkout", "-q", "-b", name, "dev")
    head = _commit(repo, {"src/a.py": text})
    _git(repo, "checkout", "-q", "dev")
    return head


def _pushed(lab: Callable[..., Run], remote: str, *heads: str) -> Run:
    run = lab({head: plan({"lint": (unit(number),)}) for number, head in enumerate(heads, 1)})
    for head in heads:
        event = HeadEvent("notice", remote, head, BASE, ACTOR, "pushed")
        run.lab.inbox.pending.append(scheduler.Head(event, head))
    run.tick(1000)
    assert {grade.head for grade in run.grades()} == set(heads)
    return run


def _started(run: Run, wanted: stale_heads.OpenHeads) -> Run:
    again = _restarted(run)
    again.engine.ports = replace(again.engine.ports, wanted=wanted)
    return again


@pytest.mark.feature("lab-start-keeps-branch-grades")
def test_a_start_keeps_the_grade_of_a_live_branch_and_ends_the_grade_of_a_gone_one(
    lab: Callable[..., Run], origin: tuple[Path, str, str], wanted: stale_heads.OpenHeads
) -> None:
    repo, remote = origin[0], f"file://{origin[0]}"
    live, gone = _branch(repo, "live", "a = 3\n"), _branch(repo, "gone", "a = 4\n")
    run = _pushed(lab, remote, live, gone)
    kept, posts = run.grade(live).run, len(run.lab.poster.posts)
    _git(repo, "update-ref", "refs/pull/7/head", gone)
    _git(repo, "branch", "-q", "-D", "gone")
    again = _started(run, wanted)
    again.tick(1100)
    assert again.lab.client.smembers(scheduler.LIVE) == {kept}
    assert again.engine.queue.pending() == [scheduler.job_id(live, unit(1))]
    ended = [(head, gate, conclusion) for head, gate, _, conclusion, *_ in again.lab.poster.posts[posts:]]
    assert ended == [(gone, "lint", "cancelled"), (gone, scheduler.REQUIRED, "cancelled")]


@pytest.mark.feature("lab-start-keeps-branch-grades")
def test_a_start_whose_branches_git_cannot_list_ends_no_grade_and_says_so(
    lab: Callable[..., Run], origin: tuple[Path, str, str], wanted: stale_heads.OpenHeads
) -> None:
    repo, remote = origin[0], f"file://{origin[0]}"
    head = _branch(repo, "live", "a = 3\n")
    run = _pushed(lab, remote, head)
    kept = run.grade(head).run
    shutil.rmtree(repo)
    again = _started(run, wanted)
    assert again.tick(1100)[-1].startswith(f"cannot list the wanted heads of {remote}: ")
    assert again.lab.client.smembers(scheduler.LIVE) == {kept}
