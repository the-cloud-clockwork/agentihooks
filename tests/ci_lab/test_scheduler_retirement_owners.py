from dataclasses import replace
from pathlib import Path

import pytest

from scripts.ci_lab import merged_retirement, scheduler
from scripts.ci_lab.retry import Policy
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, REPO, Run, unit
from tests.ci_lab.test_scheduler_obsolete_merged import prepared, replace_merged


@pytest.mark.feature("lab-obsolete-merged-retirement")
@pytest.mark.parametrize("other_repo", [False, True])
def test_exact_shared_job_survives_even_when_its_head_is_retired(tmp_path: Path, other_repo: bool) -> None:
    run, expander, old = prepared(tmp_path)
    run.push(HEAD_B, lane="dev")
    run.tick(1050)
    source = run.engine.grade(old)
    assert source is not None
    current = run.grade(HEAD_B)
    ref, slot = next(iter(source.units.items()))
    current.units[ref] = replace(slot)
    current.gates["unit"].append(ref)
    if other_repo:
        current.repo = "https://github.com/example/other.git"
    run.engine._keep(current)
    expander.merged.add(HEAD_A)
    run.tick(1100)
    assert run.engine.grade(old) is None
    assert run.engine.grade(current.run) is not None
    assert run.engine.queue.job(slot.job) is not None
    assert slot.job in run.engine.queue.pending()
    assert run.engine.queue.job(scheduler.job_id(HEAD_A, unit(3))) is None


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_retirement_keeps_a_lease_and_reap_never_readmits_it(tmp_path: Path) -> None:
    run, expander, old = prepared(tmp_path)
    [grant] = run.lease()
    token = run.engine.queue.token(grant.job)
    replace_merged(run, expander)
    assert run.engine.grade(old) is None
    assert run.engine.queue.token(grant.job) == token
    job = run.engine.queue.job(grant.job)
    assert job is not None and job.state == "leased"
    run.tick(3000)
    assert grant.job not in run.engine.queue.pending()
    job = run.engine.queue.job(grant.job)
    assert job is None or job.state == "lost"
    assert run.engine.grade(old) is None


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_retirement_preserves_newer_lane_owner(tmp_path: Path) -> None:
    run, expander, old = prepared(tmp_path)
    lane = f"{scheduler.LANES}{REPO}|{HEAD_A}|{int(scheduler.Priority.QUEUE)}"
    run.lab.client.set(lane, "new-owner")
    replace_merged(run, expander)
    assert run.engine.grade(old) is None
    assert run.lab.client.get(lane) == "new-owner"


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_interrupted_retirement_replays_after_grade_document_is_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, expander, old = prepared(tmp_path)
    forget = run.engine._forget

    def interrupted(identifier: str) -> None:
        run.lab.client.delete(scheduler.GRADES + identifier)
        raise RuntimeError("interrupted retirement")

    monkeypatch.setattr(run.engine, "_forget", interrupted)
    with pytest.raises(RuntimeError, match="interrupted retirement"):
        replace_merged(run, expander)
    monkeypatch.setattr(run.engine, "_forget", forget)
    run = Run(run.lab, run.lab.build(0, Policy()))
    run.tick(1200)
    assert run.engine.grade(old) is None
    assert old not in run.lab.client.smembers(scheduler.LIVE)
    assert run.lab.client.hget(scheduler.RECORDS, old) is None
    assert run.lab.client.hgetall(merged_retirement.RETIRING) == {}
    assert all(not identifier.startswith(HEAD_A) for identifier in run.engine.queue.pending())
    run.tick(1300)
    assert all(not identifier.startswith(HEAD_A) for identifier in run.engine.queue.pending())


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_replacement_cleanup_precedes_held_admission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run, expander, old = prepared(tmp_path)
    state = run.engine.grade(old)
    assert state is not None
    run.engine.queue.drop(HEAD_A)
    for slot in state.units.values():
        slot.held = True
    run.engine._keep(state)
    admitted = run.engine._admit

    def admission(now_ms: int) -> list[str]:
        assert old not in run.lab.client.smembers(scheduler.LIVE)
        return admitted(now_ms)

    monkeypatch.setattr(run.engine, "_admit", admission)
    replace_merged(run, expander)
    assert run.engine.grade(old) is None
    assert all(not identifier.startswith(HEAD_A) for identifier in run.engine.queue.pending())


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_shared_held_jobs_survive_retirement_admission_and_restart(tmp_path: Path) -> None:
    run, expander, old = prepared(tmp_path)
    run.push(HEAD_A, lane="feature")
    run.tick(1050)
    current = next(grade for grade in run.grades() if grade.head == HEAD_A and grade.run != old)
    obsolete = run.engine.grade(old)
    assert obsolete is not None
    run.engine.queue.drop(HEAD_A)
    for state in (obsolete, current):
        for slot in state.units.values():
            slot.held = True
        run.engine._keep(state)
    identifiers = {slot.job for slot in current.units.values()}
    run = Run(run.lab, run.lab.build(0, Policy()))
    replace_merged(run, expander)
    assert run.engine.grade(old) is None
    kept = run.engine.grade(current.run)
    assert kept is not None and not any(slot.held for slot in kept.units.values())
    assert identifiers <= set(run.engine.queue.pending())
    run = Run(run.lab, run.lab.build(0, Policy()))
    run.tick(1200)
    assert identifiers <= set(run.engine.queue.pending())
    assert run.engine.grade(old) is None


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_a_current_group_keeps_the_lease_carried_from_an_obsolete_group(tmp_path: Path) -> None:
    run, expander, old = prepared(tmp_path)
    [grant] = run.lease()
    run.push(HEAD_A, lane="stack", event="merge_group", action="checks_requested")
    run.tick(1050)
    carried_head = "f" * 40
    expander.plans[carried_head] = scheduler.frame(
        scheduler.Priority.QUEUE, "carried-tree", run.grade(HEAD_A).grader, {"unit": (unit(1), unit(4))}
    )
    run.push(carried_head, lane="stack", event="merge_group", action="checks_requested")
    run.tick(1075)
    current = run.grade(carried_head)
    assert grant.job in {slot.job for slot in current.units.values()}
    replace_merged(run, expander)
    assert run.engine.grade(old) is None
    assert run.engine.queue.token(grant.job) == grant.token
    run.finish(grant, "passed", {"seconds": 1.0})
    run.tick(1200)
    current = run.engine.grade(current.run)
    assert current is not None
    assert next(slot for slot in current.units.values() if slot.job == grant.job).outcome == "passed"
