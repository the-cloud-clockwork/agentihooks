def metrics_report_process() -> bool:
    import os
    from collections.abc import Callable, Generator
    from contextlib import contextmanager
    from types import SimpleNamespace
    from typing import Any
    from unittest.mock import Mock, patch

    from scripts.swarm import metrics, metrics_process, naming, stage_detector, stages, timing
    from scripts.swarm.store import RedisStore
    from scripts.tick.cpu_worker import Oversize, Worker
    from scripts.tick.deadline import Deadline
    from scripts.tick.steps import report

    proof_slug: Callable[[dict[str, str]], str] = getattr(naming, "proof_slug")
    slug = proof_slug(
        {
            "AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "323133", 1),
            "AGENTIHOOKS_SWARM_TASK": "metrics-report-process",
        }
    )
    now, window = 1_800_000_000_000, 3_600_000
    tasks: list[dict[str, Any]] = [{"id": "probe", "state": "open", "lane": "eng"}]
    tasks[0]["description"] = "unused task text" * 1024
    doc = {"tasks": tasks, "comments": "unused document text" * 1024}
    rows: dict[str, Any] = {name: [] for name in stages.SOURCES}
    rows["ledger_events"] = [
        {"kind": "added", "target": "tasks/probe", "ts_ms": now - 1000, "payload": "unused event text" * 1024}
    ]
    claimable: Callable[..., Any] = getattr(stages, "claimable")
    ready = claimable(doc, stages.NO_FIX_PHASE, {"eng": 1})
    expected = stage_detector.report(rows, tasks, now, window, ready)
    stage_rows: Callable[..., list[dict[str, Any]]] = getattr(stages, "stage_rows")
    expected_rows = stage_rows(slug, expected)
    sample: dict[str, Any] = {}
    stored: list[tuple[int, list[dict[str, Any]]]] = []
    store = RedisStore(Mock(incr=Mock(return_value=1)))

    def keep(_table: Any, found: list[dict[str, Any]]) -> None:
        stored.append((os.getpid(), found))

    box: Any = SimpleNamespace(append=keep)
    record: Callable[..., dict[str, Any]] = getattr(stage_detector, "record")

    @contextmanager
    def measured(*args: Any, **kwargs: Any) -> Generator[dict[str, Any], None, None]:
        yield sample

    def collect(*args: Any) -> list[str]:
        swarm = args[-1]
        compute = getattr(swarm, "stage_report", None)
        if compute is not None:
            record(box, store, slug, now, tasks, stage_detector.Settings(1, window, compute), ready)
        return []

    worker = Worker(frozenset({metrics_process.JOB}), payload_limit=8192)
    try:
        with (
            patch.object(metrics_process, "WORKER", worker),
            patch.object(metrics, "record_pass", collect),
            patch.object(stage_detector, "update_findings", Mock()),
            patch.object(stages, "read_rows", Mock(return_value=rows)),
            patch.object(timing, "step", measured),
        ):
            values: dict[str, Any] = {
                "slug": slug,
                "store": store,
                "doc": doc,
                "box": {"found": []},
                "view": None,
                "ledger": None,
                "count": 1,
                "deadline": Deadline.after(30),
            }
            run: Callable[..., Any] = getattr(report, "_metrics")
            run(SimpleNamespace(now_ms=lambda: now), values.__getitem__)
    except Oversize:
        return False
    finally:
        worker.close()
    return (
        bool(expected_rows)
        and stored == [(os.getpid(), expected_rows)]
        and sample.get("worker_pid") not in (None, os.getpid())
    )


check = metrics_report_process
