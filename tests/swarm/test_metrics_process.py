import importlib
import os
import pickle
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import metrics, stage_detector, stages, swarm_lanes
from scripts.swarm.metrics_outbox import Outbox, Settings
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline
from scripts.tick.steps import report
from tests.store_double import StoreDouble
from tests.swarm.test_stage_detector import NOW, replay

pytestmark = pytest.mark.unit
HERE = "tests.swarm.test_metrics_process"


def crash(payload: Any) -> None:
    os._exit(17)


def pause(payload: Any) -> dict[str, int]:
    task = payload[1][0]
    Path(task["id"]).touch()
    with Path(task["branch"]).open("rb") as stream:
        stream.read(1)
    return {"at": payload[2]}


@pytest.fixture
def process(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    module = importlib.import_module("scripts.swarm.metrics_process")
    worker = cpu_worker.Worker(frozenset({module.JOB, f"{HERE}.crash", f"{HERE}.pause"}))
    monkeypatch.setattr(module, "WORKER", worker)
    try:
        yield module
    finally:
        worker.close()


@contextmanager
def sample_step(sample: dict, *args: Any) -> Iterator[dict]:
    yield sample


@pytest.mark.feature("metrics-report-process")
def test_report_runs_in_its_own_process_with_the_same_input_result_and_time(
    process: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, tasks = replay()
    ready = stages.claimable({"tasks": tasks}, stages.NO_FIX_PHASE, {"eng": 7})
    expected = stage_detector.report(rows, tasks, NOW, 3_600_000, ready)
    sample: dict = {}
    monkeypatch.setattr(process.timing, "step", partial(sample_step, sample))
    assert process.WORKER is not cpu_worker.WORKER
    assert process.report(rows, tasks, NOW, 3_600_000, ready, deadline=Deadline.after(30)) == expected
    assert sample["worker_pid"] != os.getpid()
    assert sample["worker_cpu_s"] >= 0


@pytest.mark.feature("metrics-report-process")
def test_a_live_sized_snapshot_fits_the_worker_without_losing_report_inputs(
    process: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, tasks = replay()
    tasks.extend(
        {
            "id": f"old-{index}",
            "state": "open" if index < 2200 else "done",
            "lane": "eng",
            "description": f"{index}:" + "t" * 2700,
        }
        for index in range(11600)
    )
    doc = {"tasks": tasks, "comments": "d" * 32_000_000}
    ready = stages.claimable(doc, stages.NO_FIX_PHASE, {"eng": 7})
    event = {"kind": "added", "target": "tasks/old-0", "ts_ms": NOW - 1000, "payload": ""}
    rows["ledger_events"].append(event)

    def raw() -> tuple[Any, ...]:
        return rows, tasks, NOW, 3_600_000, ready

    event["payload"] = "r" * (98_100_000 - len(pickle.dumps((process.JOB, raw()))))
    original_size = len(pickle.dumps((process.JOB, raw())))
    print(
        {
            "rows_bytes": len(pickle.dumps(rows)),
            "tasks_bytes": len(pickle.dumps(tasks)),
            "ready_bytes": len(pickle.dumps(ready)),
            "job_bytes": original_size,
            "open_tasks": sum(task["state"] == "open" for task in tasks),
            "done_tasks": sum(task["state"] == "done" for task in tasks),
        }
    )
    assert 97_900_000 <= original_size <= 98_300_000
    assert original_size > cpu_worker.PAYLOAD_LIMIT
    expected = stage_detector.report(rows, tasks, NOW, 3_600_000, ready)
    sample: dict[str, Any] = {}
    monkeypatch.setattr(process.timing, "step", partial(sample_step, sample))
    assert process.report(rows, tasks, NOW, 3_600_000, ready, deadline=Deadline.after(120)) == expected
    assert sample["worker_pid"] != os.getpid()
    assert sum(sample[key] for key in ("rows_bytes", "tasks_bytes", "ready_bytes")) < 2_000_000
    assert process.WORKER.payload_limit == cpu_worker.PAYLOAD_LIMIT
    assert doc["tasks"] is tasks and len(doc["comments"]) == 32_000_000
    assert len(event["payload"]) > 30_000_000


@pytest.mark.feature("metrics-report-process")
def test_the_metrics_fresh_check_rejects_an_unprojected_oversized_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import fresh_proof, metrics_process

    check = fresh_proof.CHECKS["metrics-report-process"]
    assert check()

    def unprojected(rows: Any, tasks: Any, at: int, window: int, ready: Any, **kwargs: Any) -> Any:
        with metrics_process.timing.step("metrics report worker") as sample:
            reply = metrics_process.WORKER.run(
                metrics_process.JOB, (rows, tasks, at, window, ready), kwargs["deadline"]
            )
            if sample is not None:
                sample.update(worker_pid=reply.pid, worker_cpu_s=reply.cpu_s)
        return reply.value

    monkeypatch.setattr(metrics_process, "report", unprojected)
    assert not check()


@pytest.mark.feature("metrics-report-process")
@pytest.mark.parametrize("rule", ["scope", "park", "receipt", "feature", "focus", "watched", "review"])
def test_projection_preserves_current_readiness_and_historical_opening_rules(
    process: ModuleType, monkeypatch: pytest.MonkeyPatch, rule: str
) -> None:
    rows, tasks = replay()
    task: dict[str, Any] = {
        "id": "waiting",
        "state": "open",
        "phase": "p-doc-two",
        "slice": "slices/s",
        "lane": "eng",
        "depends_on": ["t1"],
        "branch": "waiting",
        "swarm_lane": 2,
    }
    tasks.append(task)
    doc: dict[str, Any] = {
        "tasks": tasks,
        "plans": [{"id": "plan"}],
        "phases": [
            {"id": "p-doc-one", "done": True},
            {"id": "p-doc-two", "plan": "plans/plan", "depends_on": ["p-doc-one"], "swarm_lane": 2},
        ],
        "slices": [{"id": "s", "phase": "phases/p-doc-two"}],
    }
    if rule in {"scope", "park", "receipt", "feature"}:
        task.update(
            {
                "scope": {"out_of_scope": True},
                "park": {"parked_on": ["missing"]},
                "receipt": {"awaiting": "fresh", "fresh_check": "probe"},
                "feature": {"change": "feature", "territory": ["scripts/swarm/"], "ordered": {"at": NOW - 1000}},
            }[rule]
        )
    elif rule == "focus":
        doc["freezes"] = [{"verb": "focus", "target": "phases/p-doc-two", "by": "operator"}]
    elif rule == "watched":
        doc["watched_focus"] = True
    else:
        task.update(kind="review", description="Review. Author task t1.")
        task.pop("swarm_lane")
        doc["freezes"] = [{"verb": "focus", "target": "phases/p-doc-two", "by": "operator"}]
    rows["ledger_events"].extend(
        [
            {"kind": "added", "target": "tasks/waiting", "ts_ms": NOW - 5000},
            {"kind": "checked", "target": "phases/p-doc-one", "ts_ms": NOW - 4000},
            {"kind": "focused", "target": "phases/p-doc-two", "ts_ms": NOW - 3000},
            {
                "kind": "unfrozen",
                "target": "tasks/waiting",
                "ts_ms": NOW - 2000,
                "payload": '{"cleared": ["tasks/waiting"], "unused": "ignore"}',
            },
        ]
    )
    ready = stages.claimable(doc, "p-fixes", {"eng": 7, "ci": 3})
    expected = stage_detector.report(rows, tasks, NOW, 3_600_000, ready)

    def compare(_name: str, payload: Any, _deadline: Deadline) -> cpu_worker.Reply:
        compact_rows, compact_tasks, _, _, compact_ready = payload
        assert compact_ready.seats == ready.seats and compact_ready.fix_phase == ready.fix_phase
        assert [compact_ready(row) for row in compact_tasks] == [ready(row) for row in tasks]
        assert swarm_lanes.work_lanes(compact_ready.doc) == swarm_lanes.work_lanes(doc)
        marks = stages.history(rows["ledger_events"])
        for original, compact in zip(tasks, compact_tasks, strict=True):
            assert list(map(ready.opens(original), marks)) == list(map(compact_ready.opens(compact), marks))
        assert stage_detector.report(compact_rows, compact_tasks, NOW, 3_600_000, compact_ready) == expected
        return cpu_worker.Reply(expected, 123, 0.0)

    monkeypatch.setattr(process.WORKER, "run", compare)
    assert process.report(rows, tasks, NOW, 3_600_000, ready, deadline=Deadline.after(30)) == expected


@pytest.mark.feature("metrics-report-process")
def test_record_stores_the_same_rows_at_the_original_time_and_keeps_its_cadence(
    process: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, tasks = replay()
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("scratch", "/repo", 7, 0))
    ready = stages.claimable({"tasks": tasks}, stages.NO_FIX_PHASE, {"eng": 7})
    expected = stage_detector.report(rows, tasks, NOW, 3_600_000, ready)
    monkeypatch.setattr(stages, "read_rows", lambda *args: rows)
    compute = Mock(wraps=partial(process.report, deadline=Deadline.after(30)))
    config = stage_detector.Settings(2, 3_600_000, compute)
    box = Outbox(tmp_path / "rows.sqlite", Settings("http://unused", "", ""))
    try:
        assert stage_detector.record(box, store, "scratch", NOW, tasks, config, ready) == expected
        assert box.recent(stages.TABLE.name, NOW) == sorted(
            stages.stage_rows("scratch", expected), key=lambda row: (row["ts_ms"], row["event_id"])
        )
        assert stage_detector.record(box, store, "scratch", NOW + 1000, tasks, config, ready) == expected
        assert compute.call_count == 1
    finally:
        box.close()


@pytest.mark.feature("metrics-report-process")
def test_the_tick_pass_hands_the_report_child_its_deadline_without_replacing_its_snapshot(
    process: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc, found, deadline = {"tasks": []}, [], Deadline.after(30)
    captured: list[Any] = []
    monkeypatch.setattr(metrics, "record_pass", lambda *args: captured.append(args[-1]) or [])
    values = {
        "slug": "scratch",
        "count": 7,
        "store": "store",
        "doc": doc,
        "box": {"found": found},
        "view": "view",
        "ledger": "ledger",
        "deadline": deadline,
    }
    assert report._metrics(SimpleNamespace(now_ms=lambda: NOW), values.__getitem__) == []
    (swarm,) = captured
    assert swarm.doc is doc and swarm.findings is found
    assert swarm.stage_report.func is process.report
    assert swarm.stage_report.keywords == {"deadline": deadline}


@pytest.mark.parametrize("job", ["crash", "pause"])
@pytest.mark.feature("metrics-report-process")
def test_a_dead_or_timed_out_child_is_reported_reaped_and_replaced_before_retry(
    process: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: str
) -> None:
    process.WORKER.start()
    first = process.WORKER._child
    original = process.JOB
    rows, tasks = replay()
    fifo = tmp_path / "release"
    os.mkfifo(fifo)
    with monkeypatch.context() as patch:
        patch.setattr(process, "JOB", f"{HERE}.{job}")
        with pytest.raises(cpu_worker.WorkerError, match="lost its worker|no reply"):
            process.report(
                {name: [] for name in stages.SOURCES},
                [{"id": str(tmp_path / "entered"), "branch": str(fifo)}],
                NOW,
                1,
                None,
                deadline=Deadline.after(1),
            )
    assert first.poll() is not None
    assert process.WORKER.live() == 1
    assert process.JOB == original
    assert process.report(rows, tasks, NOW, 3_600_000, None, deadline=Deadline.after(30)) == stage_detector.report(
        rows, tasks, NOW, 3_600_000
    )


@pytest.mark.feature("metrics-report-process")
def test_a_second_report_waits_for_the_same_child_and_never_starts_after_its_deadline(
    process: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process.WORKER.start()
    fifo, entered = tmp_path / "release", tmp_path / "entered"
    os.mkfifo(fifo)
    result: list[Any] = []
    failures: list[BaseException] = []
    monkeypatch.setattr(process, "JOB", f"{HERE}.pause")

    def run() -> None:
        try:
            result.append(
                process.report(
                    {name: [] for name in stages.SOURCES},
                    [{"id": str(entered), "branch": str(fifo)}],
                    NOW,
                    1,
                    None,
                    deadline=Deadline.after(10),
                )
            )
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        for _ in range(500):
            if entered.exists():
                break
            threading.Event().wait(0.01)
        assert entered.exists()
        with pytest.raises(cpu_worker.Expired, match="single flight|worker"):
            process.report({name: [] for name in stages.SOURCES}, [], NOW + 1, 1, None, deadline=Deadline.after(0.05))
        assert process.WORKER.live() == 1
        with fifo.open("wb") as stream:
            stream.write(b"1")
        thread.join(10)
        assert not thread.is_alive()
        assert failures == []
        assert entered.exists() and result == [{"at": NOW}]
    finally:
        process.WORKER.close()
        thread.join(10)
