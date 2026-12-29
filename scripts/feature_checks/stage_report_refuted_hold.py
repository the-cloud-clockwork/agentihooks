"""Live check that the stage report counts no wait for a fix whose cause is done as refuted, asked of the installed
report in its own process."""

from typing import Any
from unittest.mock import patch

NOW, WINDOW = 1_800_000_000_000, 3_600_000


def held() -> bool:
    """Whether the report leaves out a fix on a refuted cause and counts the same fix as waiting on a proven one."""
    from scripts.swarm import metrics_process
    from scripts.tick.cpu_worker import Worker

    worker = Worker(frozenset({metrics_process.JOB}))
    try:
        with patch.object(metrics_process, "WORKER", worker):
            return not _waits({"refuted": "probe"}) and _waits({"root_cause": "probe"}) == ["seat_wait"]
    finally:
        worker.close()


def _waits(proof: dict[str, str]) -> list[str]:
    """The stages the report charges to a fix whose cause is done with ``proof``."""
    from scripts.swarm import metrics_process, stages
    from scripts.tick.deadline import Deadline

    tasks: list[dict[str, Any]] = [
        {"id": "cause", "kind": "troubleshoot", "state": "done", "proof": proof},
        {"id": "fix", "kind": "code", "state": "open", "lane": "eng", "depends_on": ["cause"]},
    ]
    rows: dict[str, Any] = {name: [] for name in stages.SOURCES}
    rows["ledger_events"] = [{"kind": "added", "target": "tasks/fix", "ts_ms": NOW - 1000}]
    ready = stages.Claim({"tasks": tasks}, stages.NO_FIX_PHASE)
    found = metrics_process.report(rows, tasks, NOW, WINDOW, ready, deadline=Deadline.after(30))
    return [row["stage"] for row in found["stages"] if row["seconds"]]
