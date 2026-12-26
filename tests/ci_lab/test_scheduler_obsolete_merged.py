import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from scripts.ci_lab import evidence, merged_retirement, scheduler
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.units import Priority
from tests.ci_lab.test_scheduler import BASE, HEAD_A, HEAD_B, REPO, TREE, Inbox, Lab, Run, fake_redis, unit
from tests.ci_lab.test_scheduler_retire import OTHER_REPO, MergeGroups


@dataclass
class Replacements(MergeGroups):
    ancestors: set[tuple[str, str, str]] = field(default_factory=set)
    failures: set[str] = field(default_factory=set)
    unknown: bool = False
    ancestry_errors: set[str] = field(default_factory=set)
    checks: list[tuple[str, str, str]] = field(default_factory=list)

    def descends(self, repo: str, ancestor: str, head: str) -> bool:
        self.checks.append((repo, ancestor, head))
        if self.unknown or repo in self.ancestry_errors:
            raise subprocess.SubprocessError("unknown ancestry")
        return (repo, ancestor, head) in self.ancestors

    def groups(self, repo: str) -> frozenset[str]:
        if repo not in {REPO, OTHER_REPO}:
            raise subprocess.SubprocessError("unknown repository")
        return super().groups(repo)

    def dev_reaches(self, repo: str, head: str) -> bool:
        if repo not in {REPO, OTHER_REPO}:
            raise subprocess.SubprocessError("unknown repository")
        return super().dev_reaches(repo, head)

    def expand(self, request: scheduler.GradeRequest) -> scheduler.Plan:
        if request.head in self.failures:
            raise subprocess.SubprocessError("cannot expand replacement")
        return super().expand(request)


def prepared(tmp_path: Path, kind: str = "static") -> tuple[Run, Replacements, str]:
    expander = Replacements(
        {
            HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (unit(1, kind), unit(3, kind))}),
            HEAD_B: scheduler.frame(Priority.PROMOTION, TREE + "new", BASE, {"unit": (unit(2),)}),
        },
        ancestors={(REPO, HEAD_A, HEAD_B)},
    )
    state = Lab(fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), expander)
    run = Run(state, state.build(0, Policy()))
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    return run, expander, run.grade(HEAD_A).run


def replace_merged(run: Run, expander: Replacements) -> list[str]:
    expander.merged.add(HEAD_A)
    run.push(HEAD_B, lane="dev")
    return run.tick(1100)


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_registered_newer_development_grade_retires_merged_pending_work(tmp_path: Path) -> None:
    run, expander, old = prepared(tmp_path)
    actions = replace_merged(run, expander)
    assert (
        f"retired {old}: replaced by {run.grade(HEAD_B).run}, dropped 2 pending units, kept 0 shared jobs"
    ) in actions
    assert run.engine.grade(old) is None
    assert old not in run.lab.client.smembers(scheduler.LIVE)
    assert run.lab.client.hget(scheduler.ORIGINS, old) is None
    assert run.lab.client.hget(scheduler.REVISIONS, old) is None
    assert run.lab.client.hget(scheduler.RECORDS, old) is None
    assert run.lab.client.get(f"{scheduler.LANES}{REPO}|{HEAD_A}|{int(Priority.QUEUE)}") is None
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, unit(2))]
    run.tick(1200)
    run.tick(100000000)
    assert run.engine.grade(old) is None
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, unit(2))]


@pytest.mark.feature("lab-obsolete-merged-retirement")
@pytest.mark.parametrize(
    "control", ["missing", "same", "older", "unrelated", "unknown", "failed", "other_repo", "grade_ref", "live_group"]
)
def test_uncertain_or_ineligible_replacement_preserves_merged_grade(tmp_path: Path, control: str) -> None:
    run, expander, old = prepared(tmp_path)
    if control != "live_group":
        expander.merged.add(HEAD_A)
    if control == "older":
        expander.ancestors = {(REPO, HEAD_B, HEAD_A)}
    if control == "unrelated":
        expander.ancestors.clear()
    if control == "unknown":
        expander.unknown = True
    if control == "failed":
        expander.failures.add(HEAD_B)
    if control != "missing":
        head = HEAD_A if control == "same" else HEAD_B
        if control == "other_repo":
            from tests.ci_lab.test_scheduler_retire import _elsewhere

            _elsewhere(run, head, "dev", "push", "pushed")
        else:
            run.push(head, lane="dev", ref="refs/heads/grade/test" if control == "grade_ref" else "")
    if control == "failed":
        with pytest.raises(subprocess.SubprocessError, match="cannot expand replacement"):
            run.tick(1100)
    else:
        run.tick(1100)
    assert run.engine.grade(old) is not None
    assert old in run.lab.client.smembers(scheduler.LIVE)
    assert scheduler.job_id(HEAD_A, unit(1)) in run.engine.queue.pending()


@pytest.mark.feature("lab-obsolete-merged-retirement")
@pytest.mark.parametrize("missing", ["none", "all", "proof"])
def test_completed_registered_replacement_survives_restart_and_missing_origins(tmp_path: Path, missing: str) -> None:
    run, expander, old = prepared(tmp_path)
    run.push(HEAD_B, lane="dev")
    run.tick(1100)
    for grant in run.lease(slots=10):
        if grant.job.startswith(HEAD_B):
            run.finish(grant, "passed", {"seconds": 1.0})
    run.tick(1200)
    assert run.grade(HEAD_B).conclusion == "success"
    run.lab.client.delete(scheduler.ORIGINS)
    assert run.lab.client.hget(merged_retirement.REGISTERED, REPO) == run.grade(HEAD_B).run
    if missing != "none":
        run.lab.client.delete(merged_retirement.REPLACEMENTS)
    if missing == "all":
        run.lab.client.delete(merged_retirement.REGISTERED)
        run.lab.client.hset(
            merged_retirement.REPLACEMENTS,
            "unrelated",
            json.dumps({"run": "other", "repo": OTHER_REPO, "head": HEAD_B}),
        )
    run = Run(run.lab, run.lab.build(0, Policy()))
    expander.merged.add(HEAD_A)
    run.tick(1300)
    assert run.engine.grade(old) is None
    assert all(not identifier.startswith(HEAD_A) for identifier in run.engine.queue.pending())


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_replacement_does_not_publish_a_verdict_or_grade_for_retired_head(tmp_path: Path) -> None:
    run, expander, old = prepared(tmp_path)
    before = [post for post in run.lab.poster.posts if post[0] == HEAD_A]
    replace_merged(run, expander)
    assert run.engine.grade(old) is None
    after = [post for post in run.lab.poster.posts if post[0] == HEAD_A]
    assert after[: len(before)] == before
    assert {post[3] for post in after[len(before) :]} == {"cancelled"}
    assert run.lab.client.get(f"{scheduler.TREES}{REPO}|{TREE}") is None
    assert list(run.lab.objects.keys(evidence.head_prefix(HEAD_A))) == []
    assert not run.engine.registry.values.get(scheduler.contract.HEADS_GRADED_TOTAL)


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_a_single_newer_grade_retires_multiple_merged_generations(tmp_path: Path) -> None:
    run, expander, old = prepared(tmp_path)
    middle = "e" * 40
    expander.plans[middle] = scheduler.frame(Priority.QUEUE, TREE + "middle", BASE, {"unit": (unit(4),)})
    expander.ancestors.add((REPO, middle, HEAD_B))
    run.push(middle, lane=middle, event="merge_group", action="checks_requested")
    run.tick(1050)
    second = run.grade(middle).run
    expander.merged.add(middle)
    replace_merged(run, expander)
    assert run.engine.grade(old) is None
    assert run.engine.grade(second) is None
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, unit(2))]


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_taking_the_development_lane_registers_an_existing_grade(tmp_path: Path) -> None:
    run, expander, old = prepared(tmp_path)
    run.push(HEAD_B, lane="feature")
    run.tick(1050)
    current = run.grade(HEAD_B).run
    expander.merged.add(HEAD_A)
    run.push(HEAD_B, lane="dev")
    run.tick(1100)
    assert run.engine.grade(old) is None
    assert run.lab.client.get(f"{scheduler.LANES}{REPO}|dev|{int(Priority.PROMOTION)}") == current


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_historical_replacement_lookup_is_bounded_and_resumes_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler.Scheduler, "_grades_another", lambda *_: False)
    run, expander, old = prepared(tmp_path)
    expander.ancestors.clear()
    heads = [f"{number + 100:040x}" for number in range(50)]
    for number, head in enumerate(heads):
        expander.plans[head] = expander.plans[HEAD_B]
        run.push(head, lane="dev")
        run.tick(1100 + number)
    expander.merged.add(HEAD_A)
    for index, at in enumerate((2000, 2100, 2200)):
        before = len(expander.checks)
        run.tick(at)
        assert [head for _, _, head in expander.checks[before:]] == heads[::-1][index * 8 : (index + 1) * 8]
        assert run.lab.client.hget(merged_retirement.CURSORS, REPO) == str((index + 1) * 8)
        assert len(expander.checks) - before <= 8
        assert run.engine.grade(old) is not None
    expander.ancestors.add((REPO, HEAD_A, heads[0]))
    run = Run(run.lab, run.lab.build(0, Policy()))
    for at in range(2300, 3100, 100):
        before = len(expander.checks)
        run.tick(at)
        assert len(expander.checks) - before <= 8
    assert run.engine.grade(old) is None
