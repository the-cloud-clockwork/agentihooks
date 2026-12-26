"""Live check that every job of the last green push run of dev ran on the operator's own machines, read from GitHub."""

import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import Any

REPO = "repos/the-cloud-clockwork/agentihooks/actions"
RUNS = f"{REPO}/workflows/dev-push.yml/runs?branch=dev&event=push&status=success&per_page=1"
PER_PAGE = 100


def _read(path: str) -> Any:
    from scripts.swarm import github_reads, merge_queue

    with github_reads.calling("swarm.fresh_proof"):
        return merge_queue.rest(path, subprocess.run)


def _jobs(run: int) -> list[dict[str, Any]]:
    """Every job of a run, its later pages read side by side, since a session start waits for them."""
    from scripts.swarm.lab_start_check import CannotTell

    def page(number: int) -> dict[str, Any]:
        return _read(f"{REPO}/runs/{run}/jobs?per_page={PER_PAGE}&page={number}")

    first = page(1)
    total: int = first["total_count"]
    with ThreadPoolExecutor() as pool:
        later = list(pool.map(page, range(2, (total + PER_PAGE - 1) // PER_PAGE + 1)))
    jobs: list[dict[str, Any]] = [job for answer in (first, *later) for job in answer["jobs"]]
    if len(jobs) != total:
        raise CannotTell(f"GitHub gave {len(jobs)} of the {total} jobs of run {run}")
    return jobs


def at_home(address: str, what: str) -> bool:
    """Whether at least one job of the newest run an address lists ran and each that ran did so at home."""
    from scripts import ci_minutes
    from scripts.swarm.lab_start_check import CannotTell
    from scripts.swarm.store import SwarmError

    try:
        found = _read(address)["workflow_runs"]
        if not found:
            raise CannotTell(f"GitHub lists no {what}")
        ran = [job for job in _jobs(found[0]["id"]) if job["conclusion"] != "skipped"]
    except (SwarmError, KeyError, TypeError) as error:
        raise CannotTell(f"GitHub did not answer about the last {what}: {error}") from error
    return bool(ran) and all(map(ci_minutes.on_anton, ran))


def holds() -> bool:
    """Whether at least one job of the last green dev push ran and each that ran did so at home."""
    return at_home(RUNS, "green push run of dev")
