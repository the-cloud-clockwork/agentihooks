"""A test unit the lab scheduler reruns after a failed run: a pass on the rerun grades it flaky and writes one flake row
per batch test with the unit key as run, which the flake budget counts once from the lab; a red rerun and a pass after a
lost lease write none. The scheduler keeps those rows through scripts.ci_lab.rerun_rows."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import expand_tests, flakes, scheduler
from scripts.ci_lab.objects import LocalObjects, flakes_path
from scripts.ci_lab.outcomes import CRASH
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.store import Verdict
from scripts.ci_lab.units import Priority, Unit
from tests import flake_budget
from tests.ci_lab.test_scheduler import (
    BASE,
    FIRST_TEST,
    HEAD_A,
    HEAD_B,
    OTHER_TEST,
    REPO,
    SECOND_TEST,
    TREE,
    Expander,
    Inbox,
    Lab,
    Run,
    fake_redis,
    key,
    plan,
)
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_scheduler_retire import MergeGroups, _retired
from tests.ci_lab.test_scheduler_stale_heads import Listed, Wanted, _deliver, _pull

lab = _lab
RERUN = Policy(failed=1)
REPORT: dict[str, Any] = {"flaky": False, "seconds": 3.0, "flakes": []}
OWN: dict[str, Any] = {
    "flaky": True,
    "seconds": 3.0,
    "flakes": [{"test": FIRST_TEST, "errors": ["E own"], "tracebacks": [], "attempts": 2, "outcome": "flaky"}],
}
NOW_S = 1_800_000_000.0


def batch() -> Unit:
    """Return a test unit whose batch holds two tests."""
    return Unit(expand_tests.KIND, key(expand_tests.KIND, 1), (FIRST_TEST, OTHER_TEST))


def rerun(
    lab: Callable[..., Run],
    item: Unit,
    outcome: str,
    reports: tuple[dict[str, Any] | None, dict[str, Any]] = (REPORT, REPORT),
) -> Run:
    """Return a lab whose test unit failed its first run and ended its rerun with the outcome, each run uploading its
    report of reports, the first none when it is None."""
    run = lab({HEAD_A: plan({"unit": (item,)})}, retries=RERUN)
    run.push(HEAD_A)
    run.tick(1000)
    (first,) = run.lease()
    run.finish(first, scheduler.FAILED, reports[0])
    run.tick(1100)
    (second,) = run.lease()
    assert second.job == first.job
    run.finish(second, outcome, reports[1])
    run.tick(1200)
    return run


def rerun_rows(item: Unit, runs: int = 2) -> list[dict[str, Any]]:
    """Return the flake rows a pass on the unit's run number runs writes, one per batch test naming the run before."""
    return [
        {
            "test": test,
            "errors": [f"lab attempt {runs - 1} failed"],
            "tracebacks": [],
            "attempts": runs,
            "outcome": "flaky",
            "run": item.key,
            "run_attempt": runs,
        }
        for test in item.members
    ]


def stored_rows(run: Run, item: Unit) -> list[dict[str, Any]]:
    """Return the rows of the unit's flakes object, the only object under the flakes folder."""
    assert run.lab.objects.keys("lab/flakes/") == [flakes_path(item.kind, item.key)]
    return [json.loads(line) for line in run.lab.objects.read(flakes_path(item.kind, item.key)).decode().splitlines()]


def kept(run: Run) -> list[str]:
    """Return every kept failure object left under the uploads folder."""
    return [path for path in run.lab.objects.keys("lab/uploads/") if path.endswith("/failed.jsonl")]


def watch(run: Run, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Return the list that records, from now on, every listing of an uploads folder and every removal of kept rows
    the scheduler makes."""
    calls: list[str] = []
    store = run.lab.objects
    keys, remove = store.keys, store.remove

    def listed(prefix: str) -> list[str]:
        if prefix.startswith("lab/uploads/"):
            calls.append(f"keys {prefix}")
        return keys(prefix)

    def removed(path: str) -> None:
        if path.endswith("/failed.jsonl"):
            calls.append(f"remove {path}")
        remove(path)

    monkeypatch.setattr(store, "keys", listed)
    monkeypatch.setattr(store, "remove", removed)
    return calls


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_test_unit_red_on_its_rerun_stores_a_red_verdict_and_writes_no_flake_rows(lab: Callable[..., Run]) -> None:
    item = batch()
    run = rerun(lab, item, scheduler.FAILED)
    assert run.grade(HEAD_A).conclusion == "failure"
    assert run.store.get(item.kind, item.key) == Verdict(item.kind, item.key, False, False, 3.0)
    assert run.lab.objects.keys("lab/flakes/") == []
    assert kept(run) == []


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_red_rerun_reads_no_kept_rows_and_removes_them_once(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = batch()
    run = lab({HEAD_A: plan({"unit": (item,)})}, retries=RERUN)
    run.push(HEAD_A)
    run.tick(1000)
    (first,) = run.lease()
    run.finish(first, scheduler.FAILED, REPORT)
    run.tick(1100)
    (second,) = run.lease()
    run.finish(second, scheduler.FAILED, REPORT)
    calls = watch(run, monkeypatch)
    run.tick(1200)
    folder = f"lab/uploads/{first.job}/"
    assert calls == [f"keys {folder}", f"remove {folder}failed.jsonl"]


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_test_unit_whose_lease_is_lost_before_it_passes_writes_no_flake_rows(lab: Callable[..., Run]) -> None:
    item = batch()
    run = lab({HEAD_A: plan({"unit": (item,)})}, retries=RERUN)
    run.push(HEAD_A)
    run.tick(1000)
    (first,) = run.lease(ttl_ms=100)
    assert f"reaped {first.job} pending" in run.tick(1100)
    (second,) = run.lease()
    assert second.job == first.job
    run.finish(second, scheduler.PASSED, REPORT)
    run.tick(1200)
    assert run.store.get(item.kind, item.key) == Verdict(item.kind, item.key, True, False, 3.0)
    assert run.lab.objects.keys("lab/flakes/") == []
    assert kept(run) == []


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_test_unit_whose_worker_crashed_before_it_passes_writes_no_flake_rows(lab: Callable[..., Run]) -> None:
    item = batch()
    run = lab({HEAD_A: plan({"unit": (item,)})}, retries=RERUN)
    run.push(HEAD_A)
    run.tick(1000)
    (first,) = run.lease()
    run.finish(first, CRASH)
    run.tick(1100)
    (second,) = run.lease()
    assert second.job == first.job
    run.finish(second, scheduler.PASSED, REPORT)
    run.tick(1200)
    assert run.store.get(item.kind, item.key) == Verdict(item.kind, item.key, True, False, 3.0)
    assert run.lab.objects.keys("lab/flakes/") == []
    assert kept(run) == []


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_test_unit_that_passes_on_its_rerun_is_stored_flaky_with_one_flake_row_per_batch_test(
    lab: Callable[..., Run],
) -> None:
    item = batch()
    run = rerun(lab, item, scheduler.PASSED)
    assert run.grade(HEAD_A).conclusion == "success"
    assert run.store.get(item.kind, item.key) == Verdict(item.kind, item.key, True, True, 3.0)
    assert stored_rows(run, item) == rerun_rows(item)
    assert kept(run) == []


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_pass_after_two_failed_runs_writes_the_rows_of_the_last_failed_run(lab: Callable[..., Run]) -> None:
    item = batch()
    run = lab({HEAD_A: plan({"unit": (item,)})}, retries=Policy(failed=2))
    run.push(HEAD_A)
    run.tick(1000)
    for at, outcome in ((1100, scheduler.FAILED), (1200, scheduler.FAILED), (1300, scheduler.PASSED)):
        (grant,) = run.lease()
        run.finish(grant, outcome, REPORT)
        run.tick(at)
    assert run.store.get(item.kind, item.key) == Verdict(item.kind, item.key, True, True, 3.0)
    assert stored_rows(run, item) == rerun_rows(item, runs=3)
    assert kept(run) == []


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_pass_after_a_failed_run_and_a_lost_rerun_is_flaky_with_the_failed_runs_rows(
    lab: Callable[..., Run],
) -> None:
    item = batch()
    run = lab({HEAD_A: plan({"unit": (item,)})}, retries=Policy(lost=2, failed=1))
    run.push(HEAD_A)
    run.tick(1000)
    (first,) = run.lease()
    run.finish(first, scheduler.FAILED, REPORT)
    run.tick(1100)
    (lost,) = run.lease(ttl_ms=100)
    assert f"reaped {lost.job} pending" in run.tick(1200)
    (last,) = run.lease()
    run.finish(last, scheduler.PASSED, REPORT)
    run.tick(1300)
    assert run.store.get(item.kind, item.key) == Verdict(item.kind, item.key, True, True, 3.0)
    assert stored_rows(run, item) == [{**row, "attempts": 3, "run_attempt": 3} for row in rerun_rows(item)]
    assert kept(run) == []


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_failed_write_of_the_kept_rows_leaves_the_failed_job_for_the_next_pass(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = batch()
    run = lab({HEAD_A: plan({"unit": (item,)})}, retries=RERUN)
    run.push(HEAD_A)
    run.tick(1000)
    (first,) = run.lease()
    run.finish(first, scheduler.FAILED, REPORT)
    store = run.lab.objects
    write = store.write_once

    def refuse(path: str, data: bytes) -> bool:
        if path.endswith("/failed.jsonl"):
            raise OSError("object store unavailable")
        return write(path, data)

    monkeypatch.setattr(store, "write_once", refuse)
    with pytest.raises(OSError):
        run.tick(1100)
    job = run.engine.queue.job(first.job)
    assert job is not None and (job.state, job.outcome) == ("done", scheduler.FAILED)
    monkeypatch.setattr(store, "write_once", write)
    run.tick(1200)
    (second,) = run.lease()
    assert second.job == first.job
    run.finish(second, scheduler.PASSED, REPORT)
    run.tick(1300)
    assert run.store.get(item.kind, item.key) == Verdict(item.kind, item.key, True, True, 3.0)
    assert stored_rows(run, item) == rerun_rows(item)


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_rerun_the_queue_refuses_to_move_keeps_no_rows_and_stores_the_red_verdict(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = batch()
    run = lab({HEAD_A: plan({"unit": (item,)})}, retries=RERUN)
    run.push(HEAD_A)
    run.tick(1000)
    (first,) = run.lease()
    run.finish(first, scheduler.FAILED, REPORT)
    monkeypatch.setattr(run.engine.queue, "retry", lambda job, rank: False)
    run.tick(1100)
    assert run.store.get(item.kind, item.key) == Verdict(item.kind, item.key, False, False, 3.0)
    assert kept(run) == []


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_newer_head_that_drops_a_rerun_test_job_removes_its_kept_rows(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    item, fresh = batch(), Unit(expand_tests.KIND, key(expand_tests.KIND, 2), (SECOND_TEST,))
    run = lab({HEAD_A: plan({"unit": (item, fresh)}), HEAD_B: plan({"unit": (item, fresh)})}, retries=RERUN)
    run.push(HEAD_A)
    run.tick(1000)
    (first,) = run.lease()
    assert first.unit == item
    run.finish(first, scheduler.FAILED, REPORT)
    run.tick(1100)
    assert kept(run) == [f"lab/uploads/{first.job}/failed.jsonl"]
    calls = watch(run, monkeypatch)
    run.push(HEAD_B)
    run.tick(1200)
    assert run.grade(HEAD_A).superseded
    assert run.engine.queue.job(first.job) is None
    assert run.engine.queue.job(scheduler.job_id(HEAD_A, fresh)) is None
    assert [call for call in calls if call.startswith("remove ")] == [f"remove lab/uploads/{first.job}/failed.jsonl"]
    assert kept(run) == []


@pytest.mark.feature("lab-rerun-flake-rows")
def test_an_ejected_merge_group_removes_the_kept_rows_of_its_rerun_test_job(tmp_path: Path) -> None:
    item = batch()
    groups = MergeGroups({HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (item,)})})
    state = Lab(fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), groups)
    run = Run(state, state.build(0, RERUN))
    run.push(HEAD_A, lane=HEAD_A, event="merge_group", action="checks_requested")
    run.tick(1000)
    live = run.grade(HEAD_A).run
    (first,) = run.lease()
    run.finish(first, scheduler.FAILED, REPORT)
    run.tick(1100)
    assert kept(run) == [f"lab/uploads/{first.job}/failed.jsonl"]
    groups.gone.add(HEAD_A)
    assert _retired(live, 1) in run.tick(1200)
    assert run.engine.queue.pending() == []
    assert kept(run) == []


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_closed_pull_request_removes_the_kept_rows_of_its_rerun_test_job(tmp_path: Path) -> None:
    item = batch()
    expander = Expander({HEAD_A: plan({"unit": (item,)})})
    state = Listed(fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), expander, wanted=Wanted())
    run = Run(state, state.build(0, RERUN))
    _deliver(run, _pull("opened", HEAD_A))
    run.tick(1000)
    live = run.grade(HEAD_A).run
    (first,) = run.lease()
    run.finish(first, scheduler.FAILED, REPORT)
    run.tick(1100)
    assert kept(run) == [f"lab/uploads/{first.job}/failed.jsonl"]
    _deliver(run, _pull("closed", HEAD_A))
    assert f"closed feature of {REPO}: retired {live}, dropped 1 pending units" in run.tick(1200)
    assert run.engine.queue.pending() == []
    assert kept(run) == []


@pytest.mark.feature("lab-rerun-flake-rows")
def test_a_rerun_pass_whose_report_carries_its_own_flake_rows_writes_those_rows(lab: Callable[..., Run]) -> None:
    item = batch()
    run = rerun(lab, item, scheduler.PASSED, (None, OWN))
    assert run.store.get(item.kind, item.key) == Verdict(item.kind, item.key, True, True, 3.0)
    assert stored_rows(run, item) == OWN["flakes"]
    assert kept(run) == []


@pytest.mark.feature("lab-rerun-flake-rows")
def test_the_flake_budget_counts_each_test_of_a_rerun_flake_once_with_source_lab(
    lab: Callable[..., Run], tmp_path: Path
) -> None:
    item = batch()
    run = rerun(lab, item, scheduler.PASSED)
    exported = flakes.export(run.lab.objects, 0.0, tmp_path / "lab")
    reports = [json.loads(line) for line in exported.read_text().splitlines()]
    history = flake_budget.gather([], reports, NOW_S, flake_budget.LAB)
    again = flake_budget.gather(history, reports, NOW_S + 3600, flake_budget.LAB)
    assert again == [{"test": test, "run": item.key, "at": NOW_S, "source": "lab"} for test in item.members]
    retried = [{"test": test, "count": 1, "runs": [item.key], "sources": {item.key: "lab"}} for test in item.members]
    assert flake_budget.budget(again) == {"flaky_tests": 2, "over_budget": [], "retried": retried}
