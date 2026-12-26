from typing import Any

from scripts import gate_attempt

GATE_ATTEMPT = 2


def gate_on_dev(run: dict[str, Any]) -> bool:
    return run["head_branch"] == "dev"


def recorded(run: dict[str, Any]) -> bool:
    # ruleid: gate-first-attempt-checked-inline
    return run["status"] == "completed" and run.get("conclusion") != "skipped"


def newer_gates(rows: list[dict[str, Any]], last: int) -> list[dict[str, Any]]:
    # ruleid: gate-first-attempt-checked-inline
    return [newer for newer in rows if not (newer["id"] <= last or newer.get("conclusion") == "skipped")]


def reservation(run: dict[str, Any]) -> bool:
    # ruleid: gate-first-attempt-checked-inline
    return run["event"] == "workflow_dispatch" and run["conclusion"] == "skipped"


def reserved(item: dict[str, Any], attempt: int) -> bool:
    # ruleid: gate-first-attempt-checked-inline
    return item["event"] == "workflow_dispatch" and attempt > 1


def started_gate(run: dict[str, Any]) -> bool:
    # ruleid: gate-first-attempt-checked-inline
    return run["event"] == "workflow_dispatch" and run["run_attempt"] == 2


def lost_its_runner(run: dict[str, Any], attempt: int) -> bool:
    # ruleid: gate-first-attempt-checked-inline
    return attempt == GATE_ATTEMPT and gate_on_dev(run)


def shared(run: dict[str, Any]) -> bool:
    # ok: gate-first-attempt-checked-inline
    return run["status"] == "completed" and gate_attempt.counts(run)


def jobs_that_ran(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # ok: gate-first-attempt-checked-inline
    return [job for job in jobs if job.get("conclusion") != "skipped"]


def steps_that_ran(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # ok: gate-first-attempt-checked-inline
    return [step for step in steps if step["conclusion"] != "skipped"]
