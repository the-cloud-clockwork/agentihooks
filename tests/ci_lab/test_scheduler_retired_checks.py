from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
import requests

from scripts.ci_lab import checks, pass_times, retired_checks, scheduler
from scripts.ci_lab.checks import Output, PostInvalid, PostRefused
from scripts.ci_lab.head_index import HEADS
from scripts.ci_lab.retry import Policy
from scripts.github_app import GitAuthRefused
from tests.ci_lab.test_scheduler import CHECK_RUNS, HEAD_A, HEAD_B, REPO, SLUG, FixtureToken, Run, github, plan, unit
from tests.ci_lab.test_scheduler import restarted as posting
from tests.ci_lab.test_scheduler_obsolete_merged import prepared, replace_merged
from tests.ci_lab.test_scheduler_old_grade_posts import Closing, opened
from tests.ci_lab.test_scheduler_posts import refusing
from tests.ci_lab.test_scheduler_push_lane import _unbranched
from tests.ci_lab.test_scheduler_retire import _listing, _queued
from tests.ci_lab.test_scheduler_retire import lab as _groups
from tests.ci_lab.test_scheduler_stale_heads import OTHER_BASE, _deliver, _pull, _restarted, _wanted
from tests.ci_lab.test_scheduler_stale_heads import lab as _lab

groups = _groups
lab = _lab
CLOSED = "its pull request closed"


def _cancelled(run: Run, since: int) -> list[tuple[str, str]]:
    ended = run.lab.poster.posts[since:]
    assert [(status, conclusion) for _, _, status, conclusion, _, _ in ended] == [("completed", "cancelled")] * len(
        ended
    )
    return [(head, gate) for head, gate, *_ in ended]


def _opened(lab: Callable[..., Run]) -> Run:
    run = lab({HEAD_A: plan({"lint": (unit(1),), "types": (unit(2),)})})
    run.cache(unit(1))
    _deliver(run, _pull("opened", HEAD_A))
    run.tick(1000)
    assert run.lab.poster.moves(HEAD_A, "lint") == [("completed", "success")]
    return run


def _beside(run: Run, base: str, *gates: str) -> scheduler.State:
    held = run.grade(HEAD_A)
    other = replace(held, run="grade-beside", base=base, gates={gate: held.gates[gate] for gate in gates})
    client = run.lab.client
    client.hset(scheduler.ORIGINS, other.run, client.hget(scheduler.ORIGINS, held.run))
    client.sadd(scheduler.LIVE, other.run)
    client.sadd(HEADS + HEAD_A, other.run)
    run.engine.save(other)
    return other


@pytest.mark.feature("lab-retired-grade-ends-its-checks")
def test_a_closed_pull_request_cancels_the_open_checks_of_its_grade_and_keeps_the_completed_one(
    lab: Callable[..., Run],
) -> None:
    run = _opened(lab)
    live, posts = run.grade(HEAD_A).run, len(run.lab.poster.posts)
    _deliver(run, _pull("closed", HEAD_A))
    run.tick(1100)
    assert _cancelled(run, posts) == [(HEAD_A, "types"), (HEAD_A, scheduler.REQUIRED)]
    for _, _, _, _, output, _ in run.lab.poster.posts[posts:]:
        assert CLOSED in output.summary and output.run == live
    assert run.engine.grade(live) is None
    assert run.tick(1200) == []
    assert len(_cancelled(run, posts)) == 2


@pytest.mark.feature("lab-retired-grade-ends-its-checks")
def test_an_ejected_merge_group_cancels_the_open_checks_of_its_grade(groups: Callable[..., Run]) -> None:
    run = _queued(groups, unit(1))
    posts = len(run.lab.poster.posts)
    _listing(run).gone.add(HEAD_A)
    run.tick(1100)
    assert _cancelled(run, posts) == [(HEAD_A, "unit"), (HEAD_A, scheduler.REQUIRED)]
    assert f"no merge group ref of {REPO} carries {HEAD_A}" in run.lab.poster.posts[-1][4].summary


@pytest.mark.feature("lab-retired-grade-ends-its-checks")
def test_a_replaced_merged_grade_has_its_open_checks_cancelled(tmp_path: Path) -> None:
    run, expander, _ = prepared(tmp_path)
    posts = len(run.lab.poster.posts)
    replace_merged(run, expander)
    ended = [post for post in run.lab.poster.posts[posts:] if post[0] == HEAD_A]
    assert [(post[1], post[2], post[3]) for post in ended] == [
        ("unit", "completed", "cancelled"),
        (scheduler.REQUIRED, "completed", "cancelled"),
    ]
    assert f"replaced by {run.grade(HEAD_B).run}" in ended[0][4].summary


@pytest.mark.feature("lab-retired-grade-ends-its-checks")
def test_the_first_pass_cancels_the_open_checks_of_a_head_nothing_wants(lab: Callable[..., Run]) -> None:
    run = _opened(lab)
    posts = len(run.lab.poster.posts)
    _wanted(run).heads[REPO] = set()
    again = _restarted(run)
    again.tick(1100)
    assert _cancelled(again, posts) == [(HEAD_A, "types"), (HEAD_A, scheduler.REQUIRED)]
    assert f"no branch head or open pull request head of {REPO}" in again.lab.poster.posts[-1][4].summary


@pytest.mark.feature("lab-retired-grade-ends-its-checks")
def test_the_first_pass_cancels_the_open_checks_of_a_push_that_named_no_branch(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})})
    run.push(HEAD_A, lane="old")
    run.tick(1000)
    _unbranched(run, HEAD_A, "old")
    posts = len(run.lab.poster.posts)
    again = _restarted(run)
    again.tick(1100)
    assert _cancelled(again, posts) == [(HEAD_A, "lint"), (HEAD_A, scheduler.REQUIRED)]
    assert "named no branch" in again.lab.poster.posts[-1][4].summary


@pytest.mark.feature("lab-retired-grade-ends-its-checks")
def test_a_check_another_live_grade_of_the_head_feeds_is_not_touched(lab: Callable[..., Run]) -> None:
    run = _opened(lab)
    other = _beside(run, OTHER_BASE, "lint")
    posts = len(run.lab.poster.posts)
    _deliver(run, _pull("closed", HEAD_A))
    run.tick(1100)
    ended = [post[:4] for post in run.lab.poster.posts[posts:] if post[3] == "cancelled"]
    assert ended == [(HEAD_A, "types", "completed", "cancelled")]
    assert run.lab.client.smembers(scheduler.LIVE) == {other.run}


@pytest.mark.feature("lab-retired-grade-ends-its-checks")
def test_two_grades_of_one_head_retired_together_each_cancel_their_own_checks(lab: Callable[..., Run]) -> None:
    run = _opened(lab)
    live = run.grade(HEAD_A)
    other = _beside(run, live.base, "lint", "types")
    posts = len(run.lab.poster.posts)
    _deliver(run, _pull("closed", HEAD_A))
    run.tick(1100)
    assert sorted((post[4].run, post[1]) for post in run.lab.poster.posts[posts:]) == sorted(
        (name, gate) for name in (live.run, other.run) for gate in ("types", scheduler.REQUIRED)
    )
    assert run.lab.client.smembers(scheduler.LIVE) == set()


@pytest.mark.feature("lab-retired-grade-ends-its-checks")
@pytest.mark.parametrize(
    ("refusal", "attempts"),
    [
        (GitAuthRefused("no token"), 1),
        (PostRefused("PATCH check-runs answered 500"), 1),
        (requests.ConnectionError("connection reset by peer"), 1),
        (PostInvalid("PATCH check-runs answered 422"), 2),
    ],
)
def test_a_refused_cancel_is_named_and_the_grade_is_still_retired(
    lab: Callable[..., Run], refusal: Exception, attempts: int
) -> None:
    run = _opened(lab)
    live = run.grade(HEAD_A).run
    poster = refusing(run, refusal)
    _deliver(run, _pull("closed", HEAD_A))
    [action] = run.tick(1100)
    assert f"cannot end types of {live} on {HEAD_A}: {refusal}" in action
    assert poster.attempts == attempts
    assert run.engine.grade(live) is None
    assert run.lab.client.smembers(scheduler.LIVE) == set()
    assert run.engine.queue.pending() == []


@pytest.mark.feature("lab-retired-grade-ends-its-checks")
def test_a_scheduler_started_again_cancels_the_check_runs_it_finds_by_their_ids(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(requests, "request", github(calls))
    run = posting(lab({HEAD_A: plan({"lint": (unit(1),)})}), checks.Checks(SLUG, FixtureToken()))
    _deliver(run, _pull("opened", HEAD_A))
    run.tick(1000)
    ids = run.grade(HEAD_A).runs
    calls.clear()
    again = posting(run, checks.Checks(SLUG, FixtureToken()))
    _deliver(again, _pull("closed", HEAD_A))
    again.tick(1100)
    assert calls == [("PATCH", f"{CHECK_RUNS}/{ids[gate]}") for gate in ("lint", scheduler.REQUIRED)]


@pytest.mark.feature("lab-retired-grade-ends-its-checks")
def test_a_live_run_whose_document_is_gone_posts_nothing(tmp_path: Path) -> None:
    run, _, old = prepared(tmp_path)
    run.lab.client.delete(scheduler.GRADES + old)
    posts = len(run.lab.poster.posts)
    _listing(run).gone.add(HEAD_A)
    again = Run(run.lab, run.lab.build(0, Policy()))
    again.tick(1100)
    assert len(again.lab.poster.posts) == posts
    assert again.lab.client.hget(scheduler.ORIGINS, old) is None


class _FirstAlone(Closing):
    def post(self, head: str, gate: str, status: str, conclusion: str | None, output: Output, shadow: bool) -> int:
        if self.attempts:
            return super().post(head, gate, status, conclusion, output, shadow)
        self.attempts.append(gate)
        self.posts.append((head, gate, status, conclusion, output, shadow))
        return self.seeded[gate]


@pytest.mark.wall_clock
@pytest.mark.feature("lab-retired-grade-ends-its-checks")
def test_the_later_checks_of_a_retired_grade_close_together_four_at_a_time(lab: Callable[..., Run]) -> None:
    run, state = opened(lab, gates=8)
    poster = _FirstAlone(together=4)
    run.lab.poster = poster
    assert retired_checks.cancel(run.engine, state.run, CLOSED) == []
    assert poster.peak == 4
    assert Counter(poster.attempts) == Counter(state.runs.keys())
    assert poster.seeded == state.runs
    assert [post[2:4] for post in poster.posts] == [("completed", "cancelled")] * 9


@pytest.mark.wall_clock
@pytest.mark.feature("lab-retired-grade-ends-its-checks")
@pytest.mark.parametrize("error", [PostRefused("held"), GitAuthRefused("held"), OSError("held"), PostInvalid("held")])
def test_a_refused_later_close_is_named_and_its_siblings_still_close(lab: Callable[..., Run], error: Exception) -> None:
    run, state = opened(lab, gates=3)
    poster = _FirstAlone(refusal=error, refused="gate-1")
    run.lab.poster = poster
    named = f"cannot end gate-1 of {state.run} on {HEAD_A}: held"
    assert retired_checks.cancel(run.engine, state.run, CLOSED) == [named]
    assert Counter(poster.attempts) == Counter(state.runs.keys())
    assert {post[1] for post in poster.posts} == state.runs.keys() - {"gate-1"}


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_a_pass_names_the_closes_of_a_retired_grade_and_then_the_drop_of_its_units(lab: Callable[..., Run]) -> None:
    run = _opened(lab)
    _wanted(run).heads[REPO] = set()
    again = _restarted(run)
    with pass_times.counted() as steps:
        again.tick(1100)
    named = [name for name in steps if name in ("cancel checks", "drop units")]
    assert named == ["cancel checks", "drop units"]
