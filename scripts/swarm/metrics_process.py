import atexit
from typing import Any

from scripts.swarm import stage_detector, stages, timing
from scripts.tick.cpu_worker import Worker
from scripts.tick.deadline import Deadline

JOB = "scripts.swarm.metrics_process.compute"
WORKER = Worker(frozenset({JOB}))
atexit.register(WORKER.close)


def compute(payload: tuple[dict[str, Any], list[dict[str, Any]], int, int, stages.Claim | None]) -> dict[str, Any]:
    return stage_detector.report(*payload)


def report(
    rows: dict[str, Any],
    tasks: list[dict[str, Any]],
    now_ms: int,
    window_ms: int,
    ready: stages.Claim | None,
    *,
    deadline: Deadline,
) -> dict[str, Any]:
    with timing.step("metrics report worker") as sample:
        reply = WORKER.run(JOB, (rows, tasks, now_ms, window_ms, ready), deadline)
        if sample is not None:
            sample.update(worker_pid=reply.pid, worker_cpu_s=reply.cpu_s)
    return reply.value
