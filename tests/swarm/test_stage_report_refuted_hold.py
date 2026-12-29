"""The stage report holds a fix on a refuted cause as the claim does and counts every other task as before."""

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from scripts.feature_checks import stage_report_refuted_hold
from scripts.swarm import fresh_proof, metrics_process, stage_detector, stages
from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline
from tests.swarm.test_stage_detector import NOW, replay

pytestmark = pytest.mark.unit

Row = dict[str, Any]
WINDOW = 3_600_000
LINK = "https://github.com/o/r/issues/7"
REFUTED = {"refuted": "the queue lost nothing", "evidence": LINK, "judged_by": "operator"}
PROVEN = {"root_cause": "the queue drops a message", "evidence": LINK, "filed": "fix"}


@pytest.fixture(autouse=True)
def worker(monkeypatch: pytest.MonkeyPatch) -> Iterator[cpu_worker.Worker]:
    own = cpu_worker.Worker(frozenset({metrics_process.JOB}))
    monkeypatch.setattr(metrics_process, "WORKER", own)
    yield own
    own.close()


def pair(proof: Row) -> tuple[Row, list[Row], stages.Claim]:
    """A replay with a cause closed on this proof, its open fix and a waiting task that depends on nothing."""
    rows, tasks = replay()
    tasks += [
        {"id": "cause", "kind": "troubleshoot", "state": "done", "proof": proof},
        {"id": "fix", "kind": "code", "state": "open", "lane": "eng", "depends_on": ["cause"]},
        {"id": "other", "kind": "code", "state": "open", "lane": "eng"},
    ]
    rows["ledger_events"] += [
        {"kind": "added", "target": f"tasks/{name}", "ts_ms": NOW - age}
        for name, age in (("fix", 5000), ("other", 4000))
    ]
    return rows, tasks, stages.Claim({"tasks": tasks}, stages.NO_FIX_PHASE, {"eng": 7})


def reported(rows: Row, tasks: list[Row], ready: stages.Claim) -> Row:
    return metrics_process.report(rows, tasks, NOW, WINDOW, ready, deadline=Deadline.after(30))


def waiting(found: Row) -> list[str]:
    return sorted(name for row in found["stages"] if row["stage"] == "queue_wait" for name in row["episodes"])


@pytest.mark.parametrize(("proof", "names"), [(REFUTED, ["other"]), (PROVEN, ["fix", "other"])])
@pytest.mark.feature("stage-report-refuted-hold")
def test_the_report_counts_the_fix_only_once_its_cause_is_proven(proof: Row, names: list[str]) -> None:
    opened = {"fix": NOW - 5000, "other": NOW - 4000}
    assert waiting(reported(*pair(proof))) == [f"queue_wait:{name}:{opened[name]}" for name in names]


@pytest.mark.parametrize("proof", [REFUTED, PROVEN])
@pytest.mark.feature("stage-report-refuted-hold")
def test_every_count_equals_the_report_over_the_whole_rows(proof: Row) -> None:
    rows, tasks, ready = pair(proof)
    assert reported(rows, tasks, ready) == stage_detector.report(rows, tasks, NOW, WINDOW, ready)


@pytest.mark.parametrize(("proof", "kept"), [(REFUTED, {"refuted": REFUTED["refuted"]}), (PROVEN, None)])
@pytest.mark.feature("stage-report-refuted-hold")
def test_the_child_gets_the_refuted_mark_and_no_other_proof(
    worker: cpu_worker.Worker, monkeypatch: pytest.MonkeyPatch, proof: Row, kept: Row | None
) -> None:
    sent: list[Any] = []

    def run(_name: str, payload: Any, _deadline: Deadline) -> cpu_worker.Reply:
        sent.append(payload)
        return cpu_worker.Reply({}, 1, 0.0)

    monkeypatch.setattr(worker, "run", run)
    reported(*pair(proof))
    ((_, tasks, _, _, ready),) = sent
    for rows in (tasks, ready.doc["tasks"]):
        assert {row["id"]: row["proof"] for row in rows if "proof" in row} == ({"cause": kept} if kept else {})


@pytest.mark.feature("stage-report-refuted-hold")
def test_the_registered_check_passes_on_the_installed_report() -> None:
    assert fresh_proof.CHECKS["stage-report-refuted-hold"] is stage_report_refuted_hold.held
    assert stage_report_refuted_hold.held() is True


def markless(report: Callable[..., Row]) -> Callable[..., Row]:
    def run(rows: Row, tasks: list[Row], at: int, window: int, ready: stages.Claim, **named: Any) -> Row:
        bare = [{key: value for key, value in task.items() if key != "proof"} for task in tasks]
        return report(rows, bare, at, window, stages.Claim({"tasks": bare}, ready.fix_phase), **named)

    return run


def empty(report: Callable[..., Row]) -> Callable[..., Row]:
    return lambda *args, **named: {**report(*args, **named), "stages": []}


@pytest.mark.parametrize("broken", [markless, empty])
@pytest.mark.feature("stage-report-refuted-hold")
def test_the_check_fails_once_the_mark_is_lost_or_nothing_is_counted(
    monkeypatch: pytest.MonkeyPatch, broken: Callable[..., Any]
) -> None:
    monkeypatch.setattr(metrics_process, "report", broken(metrics_process.report))
    assert stage_report_refuted_hold.held() is False
