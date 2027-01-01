import atexit
import json
import pickle
from collections.abc import Sequence
from typing import Any, cast

from scripts.swarm import stage_detector, stages, timing
from scripts.swarm_ledger import ledger_kinds
from scripts.tick.cpu_worker import Worker
from scripts.tick.deadline import Deadline

JOB = "scripts.swarm.metrics_process.compute"
WORKER = Worker(frozenset({JOB}))
atexit.register(WORKER.close)

ROW_FIELDS = {
    "agent_events": "task kind ts_ms agent harness".split(),
    "delivery_events": "task kind ts_ms".split(),
    "ci_runs": "branch ts_ms queue_s run_s conclusion run_id attempt".split(),
    "ci_stages": "run_id attempt pickup_s stage runner seconds budget".split(),
    "host_samples": "ts_ms held_by held_spawns held_harness".split(),
    "ledger_events": "kind target ts_ms by".split(),
}
RULE_FIELDS = (
    "id state done lane phase slice plan merged_into out_of_scope depends_on parked_on pr_url kind rank "
    "claimed_by change territory intended_files ordered swarm_lane branch branch_repo repository_branches "
    "repositories awaiting fresh_check contract"
).split()


def compute(payload: tuple[dict[str, Any], list[dict[str, Any]], int, int, stages.Claim | None]) -> dict[str, Any]:
    return stage_detector.report(*payload)


def _fields(row: dict[str, Any], names: Sequence[str]) -> dict[str, Any]:
    return {name: row[name] for name in names if name in row}


def _row(name: str, row: dict[str, Any]) -> dict[str, Any]:
    found = _fields(row, ROW_FIELDS[name])
    if name == "ledger_events" and row["kind"] == stages.UNFROZEN:
        found["payload"] = json.dumps({"cleared": json.loads(row.get("payload") or "{}").get("cleared")})
    return found


def _task(row: dict[str, Any]) -> dict[str, Any]:
    found = _fields(row, RULE_FIELDS)
    if row.get("kind") == "review" and "description" in row:
        found["description"] = row["description"]
    if ledger_kinds.refuted(row):
        found["proof"] = _fields(row["proof"], [ledger_kinds.REFUTED])
    return found


def _records(doc: dict[str, Any], name: str) -> list[dict[str, Any]]:
    return cast("list[dict[str, Any]]", doc.get(name) or [])


def _ready(ready: stages.Claim | None) -> stages.Claim | None:
    if ready is None:
        return None
    source = cast("dict[str, Any]", getattr(ready, "doc"))
    doc: dict[str, Any] = {
        name: [_task(row) for row in _records(source, name)] for name in ("tasks", "phases", "plans", "slices")
    }
    doc.update(
        freezes=[_fields(row, ["verb", "target", "by", "quote"]) for row in _records(source, "freezes")],
        watched_focus=bool(source.get("watched_focus")),
        trimmed=bool(source.get("trimmed")),
    )
    return stages.Claim(doc, ready.fix_phase, ready.seats, ready.slug)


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
        projected_rows = {name: [_row(name, row) for row in rows[name]] for name in ROW_FIELDS}
        projected_tasks = [_task(task) for task in tasks]
        projected_ready = _ready(ready)
        if sample is not None:
            sample.update(
                rows_bytes=len(pickle.dumps(projected_rows)),
                tasks_bytes=len(pickle.dumps(projected_tasks)),
                ready_bytes=len(pickle.dumps(projected_ready)),
            )
        reply = WORKER.run(JOB, (projected_rows, projected_tasks, now_ms, window_ms, projected_ready), deadline)
        if sample is not None:
            sample.update(worker_pid=reply.pid, worker_cpu_s=reply.cpu_s)
    return reply.value
