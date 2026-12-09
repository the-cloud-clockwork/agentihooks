from dataclasses import replace
from pathlib import Path

import pytest

from scripts.ci_lab import scheduler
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
