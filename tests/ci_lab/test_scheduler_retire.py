import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.ci_lab import evidence, scheduler
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.units import Priority, Unit
from scripts.ci_lab.webhooks import HeadEvent
from scripts.dep_manifest import _git
from tests.ci_lab.test_scheduler import (
    ACTOR,
    BASE,
    HEAD_A,
    HEAD_B,
    OTHER_TREE,
    REPO,
    TREE,
    Expander,
    Inbox,
    Lab,
    Run,
    _commit,
    _no_tests,
    _unknown,
    fake_redis,
    pull_plan,
    unit,
)
from tests.ci_lab.test_scheduler import origin as origin

OTHER_REPO = f"{REPO}-bundle"
DAY_MS = 24 * 60 * 60 * 1000


@dataclass
class MergeGroups(Expander):
    gone: set[str | tuple[str, str]] = field(default_factory=set[str | tuple[str, str]])
    unlisted: dict[str, subprocess.SubprocessError] = field(default_factory=dict[str, subprocess.SubprocessError])
    merged: set[str] = field(default_factory=set[str])
    unreached: dict[str, subprocess.SubprocessError] = field(default_factory=dict[str, subprocess.SubprocessError])
    asked: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def groups(self, repo: str) -> frozenset[str]:
        if repo in self.unlisted:
            raise self.unlisted[repo]
        return frozenset(
            head for head in self.plans if not {head, (repo, head)} & self.gone and head not in self.merged
        )

    def dev_reaches(self, repo: str, head: str) -> bool:
        self.asked.append((repo, head))
        if head in self.unreached:
            raise self.unreached[head]
        return not {head, (repo, head)} & self.gone


@pytest.fixture
def lab(tmp_path: Path) -> Callable[..., Run]:
    def make(plans: dict[str, scheduler.Plan]) -> Run:
        client = fake_redis()
        state = Lab(client, LocalObjects(tmp_path / "objects"), Inbox(), MergeGroups(plans))
        return Run(state, state.build(0, Policy()))

    return make


def _listing(run: Run) -> MergeGroups:
    expander = run.lab.expander
    assert isinstance(expander, MergeGroups)
    return expander


def _origins(run: Run) -> dict[str, dict[str, Any]]:
    return {name: json.loads(raw) for name, raw in run.lab.client.hgetall(scheduler.ORIGINS).items()}


def _queued(lab: Callable[..., Run], *units: Unit) -> Run:
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": units})})
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    return run


def _elsewhere(run: Run, head: str, lane: str, event: str = "merge_group", action: str = "checks_requested") -> None:
    run.lab.inbox.pending.append(scheduler.Head(HeadEvent(event, OTHER_REPO, head, BASE, ACTOR, action), lane, ""))


def _retired(run: str, dropped: int, repo: str = REPO, head: str = HEAD_A) -> str:
    return f"retired {run}: no merge group ref of {repo} carries {head}, dropped {dropped} pending units"


def _stranded(run: str, dropped: int, head: str = HEAD_A) -> str:
    return f"retired {run}: {head} merged while the queue class is shed, dropped {dropped} pending units"


def _shed(run: Run) -> None:
    run.lab.client.set("agentihooks-ci:budget:1970-01-01", "1000000", ex=172800)


def _mirror(tmp_path: Path) -> scheduler.MirrorExpander:
    node = tmp_path / "node"
    _git(tmp_path, "init", "-q", "--bare", str(node))
    toolchain = Toolchain("3.12", {}, "", "", "image", {})
    return scheduler.MirrorExpander(node, tmp_path / "stores", toolchain, _no_tests, _unknown)


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_merge_group_grade_whose_ref_is_gone_leaves_the_live_set_and_loses_its_pending_jobs(
    lab: Callable[..., Run],
) -> None:
    first, second = unit(1), unit(2)
    run = _queued(lab, first, second)
    live = run.grade(HEAD_A).run
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item) for item in (first, second)]
    _listing(run).gone.add(HEAD_A)
    assert run.tick(1100) == [_retired(live, 2)]
    assert run.lab.client.smembers(scheduler.LIVE) == set()
    assert run.lab.client.get(scheduler.GRADES + live) is None
    assert _origins(run) == {}
    assert run.engine.queue.pending() == []


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_the_gone_grades_of_one_pass_are_retired_in_run_order(lab: Callable[..., Run]) -> None:
    run = lab(
        {
            HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1),)}),
            HEAD_B: scheduler.frame(Priority.QUEUE, OTHER_TREE, BASE, {"unit": (unit(2),)}),
        }
    )
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.push(HEAD_B, lane=HEAD_B, event="merge_group", action="checks_requested")
    run.tick(1000)
    heads = {grade.run: grade.head for grade in run.grades()}
    recorded = run.lab.client.hgetall(scheduler.ORIGINS)
    run.lab.client.delete(scheduler.ORIGINS)
    for name in sorted(heads, reverse=True):
        run.lab.client.hset(scheduler.ORIGINS, name, recorded[name])
    _listing(run).gone.update({HEAD_A, HEAD_B})
    assert run.tick(1100) == [_retired(name, 1, REPO, heads[name]) for name in sorted(heads)]


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_retired_merge_group_grade_posts_nothing_and_records_no_verdict(lab: Callable[..., Run]) -> None:
    run = _queued(lab, unit(1))
    posts = len(run.lab.poster.posts)
    _listing(run).gone.add(HEAD_A)
    run.tick(1100)
    assert len(run.lab.poster.posts) == posts
    assert list(run.lab.objects.keys(evidence.head_prefix(HEAD_A))) == []
    assert run.lab.client.get(f"{scheduler.TREES}{REPO}|{TREE}") is None
    assert not run.engine.registry.values.get(scheduler.contract.HEADS_GRADED_TOTAL)


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_retired_merge_group_grade_leaves_no_revision_and_no_demand_record(lab: Callable[..., Run]) -> None:
    run = _queued(lab, unit(1))
    live = run.grade(HEAD_A).run
    assert run.lab.client.hkeys(scheduler.REVISIONS) == [live]
    assert run.lab.client.hkeys(scheduler.RECORDS) == [live]
    _listing(run).gone.add(HEAD_A)
    run.tick(1100)
    assert run.lab.client.hkeys(scheduler.REVISIONS) == []
    assert run.lab.client.hkeys(scheduler.RECORDS) == []


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_forget_that_ended_before_the_live_set_exit_is_finished_by_the_next_pass(lab: Callable[..., Run]) -> None:
    run = _queued(lab, unit(1))
    live = run.grade(HEAD_A).run
    _listing(run).gone.add(HEAD_A)
    run.engine.queue.drop(HEAD_A)
    run.lab.client.delete(scheduler.GRADES + live)
    run.lab.client.hdel(scheduler.ORIGINS, live)
    assert run.tick(1100) == [f"forgot {live}"]
    assert run.lab.client.smembers(scheduler.LIVE) == set()
    assert run.lab.client.hkeys(scheduler.REVISIONS) == []
    assert run.lab.client.hkeys(scheduler.RECORDS) == []
    assert _origins(run) == {}


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_forget_that_ended_before_the_origin_delete_is_retired_again_by_the_next_pass(
    lab: Callable[..., Run],
) -> None:
    run = _queued(lab, unit(1))
    live = run.grade(HEAD_A).run
    _listing(run).gone.add(HEAD_A)
    run.engine.queue.drop(HEAD_A)
    run.lab.client.delete(scheduler.GRADES + live)
    assert run.tick(1100) == [_retired(live, 0)]
    assert run.lab.client.smembers(scheduler.LIVE) == set()
    assert run.lab.client.hkeys(scheduler.REVISIONS) == []
    assert run.lab.client.hkeys(scheduler.RECORDS) == []
    assert _origins(run) == {}


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_merge_group_grade_is_judged_by_the_merge_group_refs_of_its_own_repository(
    lab: Callable[..., Run],
) -> None:
    run = lab(
        {
            HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1),)}),
            HEAD_B: scheduler.frame(Priority.QUEUE, OTHER_TREE, BASE, {"unit": (unit(2),)}),
        }
    )
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    _elsewhere(run, HEAD_B, lane=HEAD_B)
    run.tick(1000)
    live = {grade.run for grade in run.grades()}
    _listing(run).gone.update({(REPO, HEAD_B), (OTHER_REPO, HEAD_A)})
    assert run.tick(1100) == []
    assert run.lab.client.smembers(scheduler.LIVE) == live


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_merge_group_grade_whose_ref_is_listed_keeps_its_units_and_its_verdict(lab: Callable[..., Run]) -> None:
    lost, kept = unit(1), unit(2)
    run = lab(
        {
            HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (lost,)}),
            HEAD_B: scheduler.frame(Priority.QUEUE, OTHER_TREE, BASE, {"unit": (kept,)}),
        }
    )
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.push(HEAD_B, lane=HEAD_B, event="merge_group", action="checks_requested")
    run.tick(1000)
    _listing(run).gone.add(HEAD_A)
    run.tick(1100)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, kept)]
    run.finish(run.lease()[0], "passed", {"seconds": 2.0})
    run.tick(1200)
    assert [grade.head for grade in run.grades()] == [HEAD_B]
    graded = run.grade(HEAD_B)
    assert graded.conclusion == "success"
    assert run.lab.client.get(f"{scheduler.TREES}{REPO}|{OTHER_TREE}") == graded.run


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_merge_group_grade_whose_group_merged_keeps_grading_to_its_verdict(lab: Callable[..., Run]) -> None:
    item = unit(1)
    run = _queued(lab, item)
    live = run.grade(HEAD_A).run
    recorded = _origins(run)
    _listing(run).merged.add(HEAD_A)
    assert run.tick(1100) == []
    assert run.lab.client.smembers(scheduler.LIVE) == {live}
    assert _origins(run) == recorded
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]
    run.finish(run.lease()[0], "passed", {"seconds": 2.0})
    run.tick(1200)
    assert run.grade(HEAD_A).conclusion == "success"


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_one_pass_retires_an_ejected_merge_group_grade_and_keeps_a_merged_one(lab: Callable[..., Run]) -> None:
    ejected, merged = unit(1), unit(2)
    run = lab(
        {
            HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (ejected,)}),
            HEAD_B: scheduler.frame(Priority.QUEUE, OTHER_TREE, BASE, {"unit": (merged,)}),
        }
    )
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.push(HEAD_B, lane=HEAD_B, event="merge_group", action="checks_requested")
    run.tick(1000)
    retired, kept = run.grade(HEAD_A).run, run.grade(HEAD_B).run
    _listing(run).gone.add(HEAD_A)
    _listing(run).merged.add(HEAD_B)
    assert run.tick(1100) == [_retired(retired, 1)]
    assert run.lab.client.smembers(scheduler.LIVE) == {kept}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, merged)]


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_merged_merge_group_head_is_asked_of_the_expander_once_across_passes(lab: Callable[..., Run]) -> None:
    run = _queued(lab, unit(1))
    listing = _listing(run)
    listing.merged.add(HEAD_A)
    listing.asked.clear()
    run.tick(1100)
    run.tick(1200)
    assert listing.asked == [(REPO, HEAD_A)]


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_reachability_check_git_cannot_answer_retires_nothing_of_its_repository(lab: Callable[..., Run]) -> None:
    run = lab(
        {
            HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1),)}),
            HEAD_B: scheduler.frame(Priority.QUEUE, OTHER_TREE, BASE, {"unit": (unit(2),)}),
        }
    )
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    _elsewhere(run, HEAD_B, lane=HEAD_B)
    run.tick(1000)
    unanswered, ejected = run.grade(HEAD_A).run, run.grade(HEAD_B).run
    error = subprocess.CalledProcessError(128, ["git", "ls-remote", REPO])
    _listing(run).gone.update({HEAD_A, HEAD_B})
    _listing(run).unreached[HEAD_A] = error
    assert run.tick(1100) == [
        f"cannot list the merge groups of {REPO}: {error}",
        _retired(ejected, 1, OTHER_REPO, HEAD_B),
    ]
    assert run.lab.client.smembers(scheduler.LIVE) == {unanswered}


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_head_whose_reachability_check_failed_is_retired_once_git_answers_that_no_ref_reaches_it(
    lab: Callable[..., Run],
) -> None:
    run = _queued(lab, unit(1))
    live = run.grade(HEAD_A).run
    error = subprocess.CalledProcessError(128, ["git", "ls-remote", REPO])
    _listing(run).gone.add(HEAD_A)
    _listing(run).unreached[HEAD_A] = error
    assert run.tick(1100) == [f"cannot list the merge groups of {REPO}: {error}"]
    del _listing(run).unreached[HEAD_A]
    assert run.tick(1200) == [_retired(live, 1)]


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_merged_group_with_pending_units_keeps_grading_after_budget_exhaustion(
    lab: Callable[..., Run],
) -> None:
    item = unit(1)
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (item,)})})
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    live = run.grade(HEAD_A).run
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]
    _listing(run).merged.add(HEAD_A)
    _shed(run)
    assert run.tick(1100) == []
    assert run.tick(1200) == []
    assert run.lab.client.smembers(scheduler.LIVE) == {live}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]
    [grant] = run.lease()
    run.finish(grant, "passed", {"seconds": 2.0})
    run.tick(1300)
    assert run.grade(HEAD_A).conclusion == "success"


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_merged_group_enqueues_its_units_despite_a_legacy_queue_threshold(
    lab: Callable[..., Run],
) -> None:
    item = unit(1)
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (item,)})})
    _shed(run)
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    grade = run.grade(HEAD_A)
    assert [slot.held for slot in grade.units.values()] == [False]
    _listing(run).merged.add(HEAD_A)
    assert run.tick(1100) == []
    assert run.lab.client.smembers(scheduler.LIVE) == {grade.run}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]
    [grant] = run.lease()
    run.finish(grant, "passed", {"seconds": 2.0})
    run.tick(1200)
    assert run.grade(HEAD_A).conclusion == "success"


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_restarted_scheduler_keeps_a_merged_group_with_exhausted_budget(
    lab: Callable[..., Run],
) -> None:
    item = unit(1)
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (item,)})})
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    live = run.grade(HEAD_A).run
    _listing(run).merged.add(HEAD_A)
    _shed(run)
    restarted = Run(run.lab, run.lab.build(0, Policy()))
    assert restarted.tick(1100) == []
    assert restarted.lab.client.smembers(scheduler.LIVE) == {live}
    assert restarted.tick(1200) == []
    assert restarted.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]
    [grant] = restarted.lease()
    restarted.finish(grant, "passed", {"seconds": 2.0})
    restarted.tick(1300)
    assert restarted.grade(HEAD_A).conclusion == "success"


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_merged_merge_group_grade_whose_units_all_started_grades_to_its_verdict_after_budget_exhaustion(
    lab: Callable[..., Run],
) -> None:
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1),)})})
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    live = run.grade(HEAD_A).run
    grant = run.lease()[0]
    run.tick(1050)
    _listing(run).merged.add(HEAD_A)
    _shed(run)
    run.tick(1100)
    assert run.tick(1200) == []
    assert run.lab.client.smembers(scheduler.LIVE) == {live}
    run.finish(grant, "passed", {"seconds": 2.0})
    run.tick(1300)
    assert run.grade(HEAD_A).conclusion == "success"


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_merged_group_keeps_a_requeued_started_unit_after_budget_exhaustion(
    lab: Callable[..., Run],
) -> None:
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1),)})})
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    live = run.grade(HEAD_A).run
    [grant] = run.lease(ttl_ms=100)
    run.tick(1050)
    _listing(run).merged.add(HEAD_A)
    _shed(run)
    run.tick(1100)
    assert run.engine.queue.pending() == [grant.job]
    assert run.engine.queue.leased() == []
    assert all(slot.started and not slot.outcome for slot in run.grade(HEAD_A).units.values())
    assert run.tick(1200) == []
    assert run.lab.client.smembers(scheduler.LIVE) == {live}
    assert run.engine.queue.pending() == [grant.job]
    [again] = run.lease()
    run.finish(again, "passed", {"seconds": 2.0})
    run.tick(1300)
    assert run.grade(HEAD_A).conclusion == "success"


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_live_merge_group_keeps_its_running_unit_after_budget_exhaustion(
    lab: Callable[..., Run],
) -> None:
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1),)})})
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    live = run.grade(HEAD_A).run
    [grant] = run.lease()
    run.tick(1050)
    _shed(run)
    run.tick(1100)
    assert run.tick(1200) == []
    assert run.lab.client.smembers(scheduler.LIVE) == {live}
    assert run.engine.queue.pending() == []
    assert run.engine.queue.leased() == [grant.job]
    run.finish(grant, "passed", {"seconds": 2.0})
    run.tick(1300)
    assert run.grade(HEAD_A).conclusion == "success"


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_merged_merge_group_grade_whose_waiting_job_a_worker_leased_since_its_summary_keeps_grading(
    lab: Callable[..., Run],
) -> None:
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1),)})})
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    live = run.grade(HEAD_A).run
    _listing(run).merged.add(HEAD_A)
    _shed(run)
    run.tick(1100)
    grant = run.lease()[0]
    assert run.tick(1200) == [f"posted unit in_progress on {HEAD_A}", f"posted required in_progress on {HEAD_A}"]
    assert run.lab.client.smembers(scheduler.LIVE) == {live}
    run.finish(grant, "passed", {"seconds": 2.0})
    run.tick(1300)
    assert run.grade(HEAD_A).conclusion == "success"


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_merged_group_keeps_started_and_pending_units_after_budget_exhaustion(
    lab: Callable[..., Run],
) -> None:
    first, second = unit(1), unit(2)
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (first, second)})})
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    live = run.grade(HEAD_A).run
    [grant] = run.lease()
    run.tick(1050)
    _listing(run).merged.add(HEAD_A)
    _shed(run)
    run.tick(1100)
    assert run.tick(1200) == []
    assert run.lab.client.smembers(scheduler.LIVE) == {live}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, second)]
    assert run.engine.queue.leased() == [grant.job]


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_a_carried_group_enqueues_without_waiting_for_budget_reset(
    lab: Callable[..., Run],
) -> None:
    item = unit(1)
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (item,)})})
    _shed(run)
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    live = run.grade(HEAD_A).run
    assert run.tick(1100) == []
    assert run.lab.client.smembers(scheduler.LIVE) == {live}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]
    assert [slot.held for slot in run.grade(HEAD_A).units.values()] == [False]
    assert run.tick(DAY_MS + 1000) == []
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]


@pytest.mark.feature("lab-lease-live-groups-first")
def test_a_merged_merge_group_grade_queued_first_leases_after_a_live_group_queued_later(
    lab: Callable[..., Run],
) -> None:
    merged, live = unit(1), unit(2)
    run = lab(
        {
            HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (merged,)}),
            HEAD_B: scheduler.frame(Priority.QUEUE, OTHER_TREE, BASE, {"unit": (live,)}),
        }
    )
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    run.push(HEAD_B, lane=HEAD_B, event="merge_group", action="checks_requested")
    run.tick(1050)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, merged), scheduler.job_id(HEAD_B, live)]
    _listing(run).merged.add(HEAD_A)
    run.tick(1100)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, live), scheduler.job_id(HEAD_A, merged)]
    assert [grant.job for grant in run.lease()] == [scheduler.job_id(HEAD_B, live)]


@pytest.mark.feature("lab-lease-live-groups-first")
def test_units_admitted_for_a_merged_head_after_a_failed_admit_lease_after_a_live_group_queued_later(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    merged, live = unit(1), unit(2)
    run = lab(
        {
            HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (merged,)}),
            HEAD_B: scheduler.frame(Priority.QUEUE, OTHER_TREE, BASE, {"unit": (live,)}),
        }
    )
    enqueue = run.engine.queue.enqueue

    def failing(*args: object, **kwargs: object) -> list[str]:
        raise ConnectionError("the lab Redis went away")

    monkeypatch.setattr(run.engine.queue, "enqueue", failing)
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    with pytest.raises(ConnectionError):
        run.tick(1000)
    assert [slot.held for slot in run.grade(HEAD_A).units.values()] == [True]
    monkeypatch.setattr(run.engine.queue, "enqueue", enqueue)
    _listing(run).merged.add(HEAD_A)
    run.tick(1100)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, merged)]
    run.push(HEAD_B, lane=HEAD_B, event="merge_group", action="checks_requested")
    run.tick(1200)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, live), scheduler.job_id(HEAD_A, merged)]


@pytest.mark.feature("lab-lease-live-groups-first")
def test_a_merged_head_whose_demote_failed_is_asked_and_demoted_again_on_the_next_pass(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _queued(lab, unit(1))
    demote = run.engine.queue.demote
    calls: list[str] = []

    def failing(head: str) -> list[str]:
        calls.append(head)
        if len(calls) == 1:
            raise ConnectionError("the lab Redis went away")
        return demote(head)

    monkeypatch.setattr(run.engine.queue, "demote", failing)
    listing = _listing(run)
    listing.merged.add(HEAD_A)
    listing.asked.clear()
    with pytest.raises(ConnectionError):
        run.tick(1100)
    run.tick(1200)
    run.tick(1300)
    assert calls == [HEAD_A, HEAD_A]
    assert listing.asked == [(REPO, HEAD_A), (REPO, HEAD_A)]


@pytest.mark.feature("lab-retire-gone-merge-groups")
@pytest.mark.parametrize(
    "error",
    [
        subprocess.CalledProcessError(128, ["git", "ls-remote", REPO]),
        subprocess.TimeoutExpired(["git", "ls-remote", REPO], scheduler.GROUPS_TIMEOUT_S),
    ],
)
def test_a_merge_group_listing_git_cannot_produce_retires_nothing(
    lab: Callable[..., Run], error: subprocess.SubprocessError
) -> None:
    item = unit(1)
    run = _queued(lab, item)
    _listing(run).gone.add(HEAD_A)
    _listing(run).unlisted[REPO] = error
    assert run.tick(1100) == [f"cannot list the merge groups of {REPO}: {error}"]
    assert run.lab.client.smembers(scheduler.LIVE) == {run.grade(HEAD_A).run}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_listing_git_cannot_produce_for_one_repository_still_retires_the_gone_grades_of_another(
    lab: Callable[..., Run],
) -> None:
    run = lab(
        {
            HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1),)}),
            HEAD_B: scheduler.frame(Priority.QUEUE, OTHER_TREE, BASE, {"unit": (unit(2),)}),
        }
    )
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    _elsewhere(run, HEAD_B, lane=HEAD_B)
    run.tick(1000)
    unlisted, listed = run.grade(HEAD_A).run, run.grade(HEAD_B).run
    error = subprocess.CalledProcessError(128, ["git", "ls-remote", REPO])
    _listing(run).unlisted[REPO] = error
    _listing(run).gone.update({HEAD_A, HEAD_B})
    assert run.tick(1100) == [
        f"cannot list the merge groups of {REPO}: {error}",
        _retired(listed, 1, OTHER_REPO, HEAD_B),
    ]
    assert run.lab.client.smembers(scheduler.LIVE) == {unlisted}


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_retired_merge_group_grade_leaves_the_jobs_another_live_grade_of_its_head_holds(
    lab: Callable[..., Run],
) -> None:
    item = unit(1)
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (item,)})})
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.push(HEAD_A, lane="dev")
    run.tick(1000)
    queued, pushed = sorted(run.grades(), key=lambda grade: grade.tier)
    assert (queued.tier, pushed.tier) == (Priority.QUEUE, Priority.PROMOTION)
    _listing(run).gone.add(HEAD_A)
    assert run.tick(1100)[0] == _retired(queued.run, 0)
    assert run.lab.client.smembers(scheduler.LIVE) == {pushed.run}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_retired_merge_group_grade_leaves_the_jobs_a_live_grade_of_its_head_in_another_repository_holds(
    lab: Callable[..., Run],
) -> None:
    item = unit(1)
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (item,)})})
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    _elsewhere(run, HEAD_A, lane="dev", event="push", action="pushed")
    run.tick(1000)
    queued, pushed = sorted(run.grades(), key=lambda grade: grade.tier)
    assert (queued.repo, pushed.repo) == (REPO, OTHER_REPO)
    _listing(run).gone.add(HEAD_A)
    assert run.tick(1100)[0] == _retired(queued.run, 0)
    assert run.lab.client.smembers(scheduler.LIVE) == {pushed.run}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_retired_merge_group_grade_leaves_its_leased_jobs_running(lab: Callable[..., Run]) -> None:
    leased, waiting = unit(1), unit(2)
    run = _queued(lab, leased, waiting)
    live = run.grade(HEAD_A).run
    [grant] = run.lease()
    _listing(run).gone.add(HEAD_A)
    assert run.tick(1100) == [_retired(live, 1)]
    assert run.engine.queue.pending() == []
    assert run.engine.queue.leased() == [grant.job]


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_an_expired_lease_of_a_retired_merge_group_grade_is_requeued_once_and_then_lost(
    lab: Callable[..., Run],
) -> None:
    run = _queued(lab, unit(1))
    live = run.grade(HEAD_A).run
    [first] = run.lease(ttl_ms=100)
    _listing(run).gone.add(HEAD_A)
    assert run.tick(1050) == [_retired(live, 0)]
    assert run.tick(1100) == [f"reaped {first.job} pending"]
    [second] = run.lease(ttl_ms=100)
    assert run.tick(1300) == [f"reaped {second.job} lost"]
    assert run.engine.queue.pending() == []
    assert run.engine.queue.leased() == []


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_merge_group_grade_pushed_to_a_grade_ref_is_never_retired(lab: Callable[..., Run]) -> None:
    item = unit(1)
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (item,)})})
    ref = f"{scheduler.GRADE_REFS}feature"
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested", ref=ref)
    run.tick(1000)
    _listing(run).gone.add(HEAD_A)
    run.tick(1100)
    assert run.lab.client.smembers(scheduler.LIVE) == {run.grade(HEAD_A).run}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_pull_request_grade_is_never_retired_for_a_missing_merge_group_ref(lab: Callable[..., Run]) -> None:
    item = unit(1)
    run = lab({HEAD_A: pull_plan({"lint": (item,)})})
    run.push(HEAD_A, event="pull_request", action="opened")
    run.tick(1000)
    _listing(run).gone.add(HEAD_A)
    run.tick(1100)
    assert run.lab.client.smembers(scheduler.LIVE) == {run.grade(HEAD_A).run}
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_grade_records_its_origin_when_it_starts(lab: Callable[..., Run]) -> None:
    run = _queued(lab, unit(1))
    origin = {"tier": int(Priority.QUEUE), "repo": REPO, "head": HEAD_A, "ref": ""}
    assert _origins(run) == {run.grade(HEAD_A).run: origin}


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_live_grade_with_no_origin_gets_one_from_its_grade_document(lab: Callable[..., Run]) -> None:
    run = _queued(lab, unit(1))
    recorded = _origins(run)
    run.lab.client.delete(scheduler.ORIGINS)
    assert run.tick(1100) == []
    assert _origins(run) == recorded


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_grade_document_with_no_ref_gives_an_origin_with_an_empty_ref(lab: Callable[..., Run]) -> None:
    run = _queued(lab, unit(1))
    live = run.grade(HEAD_A).run
    recorded = _origins(run)
    document = scheduler.grade_document(run.lab.client.hgetall(scheduler.GRADES + live))
    del document["ref"]
    run.lab.client.set(scheduler.GRADES + live, json.dumps(document))
    run.lab.client.delete(scheduler.ORIGINS)
    run.tick(1100)
    assert _origins(run) == recorded


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_live_grade_with_no_origin_gets_its_grade_ref_from_its_grade_document(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1),)})})
    ref = f"{scheduler.GRADE_REFS}feature"
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested", ref=ref)
    run.tick(1000)
    recorded = _origins(run)
    assert [entry["ref"] for entry in recorded.values()] == [ref]
    run.lab.client.delete(scheduler.ORIGINS)
    run.tick(1100)
    assert _origins(run) == recorded


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_live_run_with_no_grade_document_holds_no_other_origin_back(lab: Callable[..., Run]) -> None:
    run = _queued(lab, unit(1))
    recorded = _origins(run)
    run.lab.client.delete(scheduler.ORIGINS)
    run.lab.client.sadd(scheduler.LIVE, "0")
    run.tick(1100)
    assert _origins(run) == recorded


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_pass_reads_a_grade_document_for_the_origins_only_when_a_live_grade_has_no_origin(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _queued(lab, unit(1))
    read = Mock(wraps=run.lab.client.hgetall)
    monkeypatch.setattr(run.lab.client, "hgetall", read)
    run.tick(1100)
    steady = read.call_count
    run.lab.client.delete(scheduler.ORIGINS)
    read.reset_mock()
    run.tick(1200)
    assert read.call_count == steady + 1


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_a_live_grade_with_no_origin_is_retired_in_the_pass_that_records_it(lab: Callable[..., Run]) -> None:
    run = _queued(lab, unit(1))
    live = run.grade(HEAD_A).run
    run.lab.client.delete(scheduler.ORIGINS)
    _listing(run).gone.add(HEAD_A)
    assert run.tick(1100) == [_retired(live, 1)]
    assert run.lab.client.smembers(scheduler.LIVE) == set()
    assert _origins(run) == {}


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_the_origin_of_a_run_that_is_no_longer_live_is_removed(lab: Callable[..., Run]) -> None:
    run = _queued(lab, unit(1))
    recorded = _origins(run)
    run.lab.client.hset(scheduler.ORIGINS, "closed", json.dumps(next(iter(recorded.values()))))
    run.tick(1100)
    assert _origins(run) == recorded


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_the_mirror_expander_lists_the_head_of_every_merge_group_ref(
    tmp_path: Path, origin: tuple[Path, str, str]
) -> None:
    repo, base, head = origin
    _git(repo, "branch", f"gh-readonly-queue/dev/pr-1-{base}", head)
    _git(repo, "branch", "feature", base)
    expander = _mirror(tmp_path)
    assert expander.groups(f"file://{repo}") == frozenset({head})
    _git(repo, "branch", "-D", f"gh-readonly-queue/dev/pr-1-{base}")
    assert expander.groups(f"file://{repo}") == frozenset()


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_the_mirror_expander_fails_for_a_repository_git_cannot_list(tmp_path: Path) -> None:
    expander = _mirror(tmp_path)
    with pytest.raises(subprocess.CalledProcessError):
        expander.groups(f"file://{tmp_path / 'missing'}")


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_the_mirror_expander_bounds_the_merge_group_listing_by_its_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expander = _mirror(tmp_path)
    listed = subprocess.CompletedProcess[str]([], 0, stdout=f"{HEAD_A}\trefs/heads/gh-readonly-queue/dev/pr-1\n")
    listing = Mock(return_value=listed)
    monkeypatch.setattr(subprocess, "run", listing)
    assert expander.groups(REPO) == frozenset({HEAD_A})
    assert listing.call_args.kwargs["timeout"] == 30.0


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_the_mirror_expander_says_dev_reaches_only_heads_the_dev_head_descends_from(
    tmp_path: Path, origin: tuple[Path, str, str]
) -> None:
    repo, base, head = origin
    _git(repo, "checkout", "-q", "-b", "feature", head)
    branched = _commit(repo, {"src/a.py": "a = 3\n"})
    _git(repo, "checkout", "-q", "dev")
    expander = _mirror(tmp_path)
    expander.merge_base(f"file://{repo}", branched)
    found = {sha: expander.dev_reaches(f"file://{repo}", sha) for sha in (head, base, branched)}
    assert found == {head: True, base: True, branched: False}


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_dev_reachability_fetches_a_candidate_absent_from_the_mirror(
    tmp_path: Path, origin: tuple[Path, str, str]
) -> None:
    repo, base, head = origin
    _git(repo, "checkout", "-q", "-b", "feature", head)
    branched = _commit(repo, {"src/a.py": "a = 3\n"})
    _git(repo, "checkout", "-q", "dev")
    expander = _mirror(tmp_path)
    found = {sha: expander.dev_reaches(f"file://{repo}", sha) for sha in (head, base, branched)}
    assert found == {head: True, base: True, branched: False}


@pytest.mark.feature("lab-retire-keeps-merged-groups")
def test_the_mirror_expander_fails_to_say_whether_dev_reaches_a_head_of_a_repository_git_cannot_list(
    tmp_path: Path, origin: tuple[Path, str, str]
) -> None:
    missing = f"file://{tmp_path / 'missing'}"
    with pytest.raises(subprocess.CalledProcessError):
        _mirror(tmp_path).dev_reaches(missing, origin[2])
