"""The flake rows a failed lab test job keeps for its scheduler rerun.

The scheduler stores them before the job is runnable again, reads them as flaky rows when the rerun passes, and removes
them once the job ends with a result or its pending rerun is dropped, so a fresh job under the same id never reads them.
"""

import json
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any

from scripts import dep_manifest
from scripts.ci_lab import expand_tests
from scripts.ci_lab.objects import Objects, failed_path
from scripts.ci_lab.outcomes import FAILED
from scripts.ci_lab.pass_times import step
from scripts.ci_lab.queue import Job, Queue

__all__ = ["dropped", "ended", "kept", "rerun", "rows"]


def rerun(objects: Objects, job: Job, retry: Callable[[Job], bool]) -> bool:
    """Move a finished job back to pending through retry, a failed test job first storing this run's flake rows in
    place of any an earlier run kept, so it is runnable again only once they are stored; return whether it moved, a
    refused move keeping no rows."""
    keeps = job.outcome == FAILED and job.unit.kind == expand_tests.KIND
    if keeps:
        objects.remove(failed_path(job.id))
        objects.write_once(failed_path(job.id), rows(job))
    moved = retry(job)
    if keeps and not moved:
        objects.remove(failed_path(job.id))
    return moved


def kept(objects: Objects, job: Job) -> list[dict[str, Any]]:
    """Return the flake rows a job's failed run kept for its rerun, each with the unit key as run and the number of
    runs as attempts and run_attempt; none when no failed run kept rows."""
    path = failed_path(job.id)
    if path not in objects.keys(str(PurePosixPath(path).parent) + "/"):
        return []
    runs = job.attempts + 1
    found = [json.loads(line) for line in objects.read(path).decode().splitlines()]
    return [{**row, "attempts": runs, "outcome": "flaky", "run": job.unit.key, "run_attempt": runs} for row in found]


@step("rerun ended")
def ended(objects: Objects, job: Job) -> None:
    """Remove the flake rows a job that ran again kept, once it ends with a result."""
    if job.attempts:
        objects.remove(failed_path(job.id))


@step("drop units")
def dropped(queue: Queue, objects: Objects, head: str, drop: Callable[[str], list[str]]) -> list[str]:
    """Drop the head's pending jobs through drop, a queue drop or supersede, and remove the kept flake rows of each
    dropped test job that ran again, so a fresh job under its id never reads them; return the dropped jobs."""
    again = {
        job.id
        for job in queue.jobs(sorted(queue.members(head, "pending")))
        if job is not None and job.attempts and job.unit.kind == expand_tests.KIND
    }
    gone = drop(head)
    for name in again.intersection(gone):
        objects.remove(failed_path(name))
    return gone


def rows(job: Job) -> bytes:
    """Return the flake rows a failed test job keeps for its rerun as JSON lines, one per batch test naming the failed
    lab attempt, since the report of a red run names no failing test."""
    error = f"lab attempt {job.attempts + 1} failed"
    found = [{"test": dep_manifest.node(test), "errors": [error], "tracebacks": []} for test in job.unit.members]
    return "".join(json.dumps(row) + "\n" for row in found).encode()
