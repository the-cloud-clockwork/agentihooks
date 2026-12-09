import json
from pathlib import Path

import pytest

from scripts.ci_lab import expand_tests, merged_retirement, rerun_rows, scheduler
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.units import Priority
from tests.ci_lab.test_scheduler import BASE, HEAD_A, HEAD_B, REPO, TREE, Inbox, Lab, Run, fake_redis, unit
from tests.ci_lab.test_scheduler_obsolete_merged import Replacements, prepared, replace_merged
from tests.ci_lab.test_scheduler_retire import OTHER_REPO, _elsewhere


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_a_missing_ancestry_capability_keeps_the_merged_grade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run, expander, old = prepared(tmp_path)
    monkeypatch.delattr(Replacements, "descends")
    replace_merged(run, expander)
    assert run.engine.grade(old) is not None
    assert old in run.lab.client.smembers(scheduler.LIVE)
    assert scheduler.job_id(HEAD_A, unit(1)) in run.engine.queue.pending()


@pytest.mark.feature("lab-obsolete-merged-retirement")
@pytest.mark.parametrize(
    ("lane", "event", "action"), [("feature", "push", "pushed"), ("dev", "merge_group", "checks_requested")]
)
def test_only_development_promotion_registration_can_replace_a_merged_grade(
    tmp_path: Path, lane: str, event: str, action: str
) -> None:
    run, expander, old = prepared(tmp_path)
    expander.merged.add(HEAD_A)
    run.push(HEAD_B, lane=lane, event=event, action=action)
    run.tick(1100)
    assert run.engine.grade(old) is not None
    assert run.lab.client.hget(merged_retirement.REPLACEMENTS, f"{REPO}|{HEAD_B}") is None


@pytest.mark.feature("lab-obsolete-merged-retirement")
@pytest.mark.parametrize("first_lane", ["dev", "feature"])
def test_registered_replacement_evidence_persists_without_current_merge_groups(tmp_path: Path, first_lane: str) -> None:
    plan = scheduler.frame(Priority.PROMOTION, TREE, BASE, {"unit": (unit(2),)})
    expander = Replacements({HEAD_B: plan})
    state = Lab(fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), expander)
    run = Run(state, state.build(0, Policy()))
    run.push(HEAD_B, lane=first_lane)
    run.tick(1000)
    if first_lane == "feature":
        assert run.lab.client.hget(merged_retirement.REPLACEMENTS, f"{REPO}|{HEAD_B}") is None
        run.push(HEAD_B, lane="dev")
        run.tick(1100)
    proof = run.lab.client.hget(merged_retirement.REPLACEMENTS, f"{REPO}|{HEAD_B}")
    assert json.loads(proof) == {"run": run.grade(HEAD_B).run, "repo": REPO, "head": HEAD_B}


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_a_failed_repository_lookup_does_not_hold_other_repository_retirement(tmp_path: Path) -> None:
    run, expander, old = prepared(tmp_path)
    _elsewhere(run, HEAD_A, HEAD_A)
    run.tick(1025)
    other = next(grade.run for grade in run.grades() if grade.repo == OTHER_REPO and grade.tier == Priority.QUEUE)
    run.push(HEAD_B, lane="dev")
    _elsewhere(run, HEAD_B, "dev", "push", "pushed")
    run.tick(1050)
    expander.ancestors.add((OTHER_REPO, HEAD_A, HEAD_B))
    expander.ancestry_errors.add(REPO)
    expander.merged.add(HEAD_A)
    run.tick(1100)
    assert run.engine.grade(old) is not None
    assert run.engine.grade(other) is None
    assert scheduler.job_id(HEAD_A, unit(1)) in run.engine.queue.pending()


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_retirement_removes_kept_rows_for_a_requeued_test_job(tmp_path: Path) -> None:
    run, expander, old = prepared(tmp_path, kind=expand_tests.KIND)
    state = run.engine.grade(old)
    assert state is not None
    identifier = next(iter(state.units.values())).job
    job = run.engine.queue.job(identifier)
    assert job is not None
    assert run.engine.queue.claim(job, "worker", "token", 2000, 1000)
    assert run.engine.queue.finish(job, "token", "failed")
    job = run.engine.queue.job(identifier)
    assert job is not None and run.engine.queue.retry(job)
    path = rerun_rows.failed_path(identifier)
    run.lab.objects.write_once(path, b"kept rows")
    assert run.lab.objects.read(path) == b"kept rows"
    replace_merged(run, expander)
    assert run.engine.grade(old) is None
    assert list(run.lab.objects.keys(path.rpartition("/")[0])) == []
