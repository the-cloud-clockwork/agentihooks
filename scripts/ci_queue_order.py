import io
import json
import os
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import scripts.ci_budget.jobs
from scripts.ci_gate_shards import api

read_jobs = cast("Callable[[str, int], list[dict[str, Any]]]", scripts.ci_budget.jobs.read_jobs)
POLL_SECONDS = 60
QUEUE_CHECK_TIMEOUT_SECONDS = 45 * 60
GROUP_WORK_SECONDS = 34 * 60
ADMISSION_BOUND_SECONDS = QUEUE_CHECK_TIMEOUT_SECONDS - GROUP_WORK_SECONDS


def record(endpoint: str) -> dict[str, Any]:
    return cast("list[dict[str, Any]]", api(endpoint))[0]


def expected_shards(archive: bytes) -> set[str] | None:
    with zipfile.ZipFile(io.BytesIO(archive)) as source:
        if "queue-plan.txt" not in source.namelist():
            return None
        lines = source.read("queue-plan.txt").decode().splitlines()
    plans = [line.partition("=")[2] for line in lines if line.startswith("queue_312=")]
    if len(plans) != 1:
        raise ValueError("The predecessor must publish exactly one queue shard plan")
    rows = json.loads(f"[{plans[0]}]")
    names = {f"unit ({row['python-version']}, {row['shard']})" for row in rows}
    if not names or len(names) != len(rows):
        raise ValueError("The predecessor queue shard plan is empty or duplicated")
    return names


def assigned(jobs: list[dict[str, Any]], expected: set[str]) -> bool:
    groups = {job["name"]: job for job in jobs}
    if len(groups) != len(jobs):
        raise ValueError("The predecessor has duplicate job identities")
    support = [job for job in jobs if job["name"].split(" (", 1)[0] in {"collect", "test-count", "split"}]
    if {job["name"].split(" (", 1)[0] for job in support} != {"collect", "test-count", "split"}:
        return False
    if not expected or not expected <= groups.keys():
        return False
    demand = [job for job in support if job.get("conclusion") != "skipped"] + [groups[name] for name in expected]
    return all(
        job.get("status") in {"in_progress", "completed"}
        and job.get("conclusion") in {None, "success"}
        and bool(job.get("runner_id"))
        and bool(job.get("started_at"))
        for job in demand
    )


def predecessor(repository: str, base: str) -> dict[str, Any] | None:
    pages = cast(
        "list[dict[str, Any]]",
        api(f"repos/{repository}/actions/workflows/test.yml/runs?event=merge_group&head_sha={base}&per_page=100"),
    )
    runs = [
        run
        for page in pages
        for run in page["workflow_runs"]
        if run["head_sha"] == base
        and run["event"] == "merge_group"
        and run["head_branch"].startswith("gh-readonly-queue/dev/")
    ]
    return max(runs, key=lambda run: (run["id"], run["run_attempt"])) if runs else None


def planned(
    repository: str, run: dict[str, Any], split: dict[str, Any], plans: dict[tuple[int, int], set[str] | None]
) -> set[str] | None:
    key = (run["id"], run["run_attempt"])
    if key in plans:
        return plans[key]
    pages = cast(
        "list[dict[str, Any]]",
        api(f"repos/{repository}/actions/runs/{run['id']}/artifacts?per_page=100&name=split-3.12"),
    )
    artifacts = [
        artifact
        for page in pages
        for artifact in page["artifacts"]
        if artifact["name"] == "split-3.12"
        and not artifact["expired"]
        and artifact["created_at"] >= split["started_at"]
    ]
    if len(artifacts) != 1:
        return None
    archive = cast("bytes", api(f"repos/{repository}/actions/artifacts/{artifacts[0]['id']}/zip", binary=True))
    expected = expected_shards(archive)
    plans[key] = expected
    return expected


def admitted(
    repository: str, base: str, ref: str, head: str, plans: dict[tuple[int, int], set[str] | None]
) -> bool | None:
    if not ref.startswith("refs/heads/gh-readonly-queue/dev/"):
        raise ValueError("Admission requires a development merge queue group")
    try:
        current = record(f"repos/{repository}/git/ref/{ref.removeprefix('refs/')}")
    except subprocess.CalledProcessError as error:
        if "(HTTP 404)" not in str(error.stderr):
            raise
        print("The queue group has been removed; waiting for workflow cancellation")
        return None
    if current["ref"] != ref or current["object"]["sha"] != head:
        raise ValueError("The queue group is no longer current")
    comparison = record(f"repos/{repository}/compare/{base}...dev")
    if comparison["status"] in {"identical", "ahead"}:
        return True
    run = predecessor(repository, base)
    if run is None:
        return False
    if run["status"] == "completed":
        if run["conclusion"] != "success":
            raise ValueError("The predecessor queue group did not succeed")
        latest = record(f"repos/{repository}/actions/runs/{run['id']}")
        return (
            latest["run_attempt"] == run["run_attempt"]
            and latest["status"] == "completed"
            and latest["conclusion"] == "success"
        )
    jobs = read_jobs(f"repos/{repository}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs", 100)
    splits = [job for job in jobs if job["name"] == "split (3.12)" and job["conclusion"] == "success"]
    if len(splits) != 1:
        return False
    expected = planned(repository, run, splits[0], plans)
    if expected is None or not assigned(jobs, expected):
        return False
    latest = record(f"repos/{repository}/actions/runs/{run['id']}")
    if latest["run_attempt"] != run["run_attempt"] or latest.get("conclusion") in {"failure", "cancelled", "timed_out"}:
        return False
    print(f"Predecessor run {run['id']} attempt {run['run_attempt']} assigned all {len(expected)} original shards")
    return True


def leg_current(repository: str, ref: str, head: str) -> bool:
    try:
        current = record(f"repos/{repository}/git/ref/{ref.removeprefix('refs/')}")
    except subprocess.CalledProcessError as error:
        if "(HTTP 404)" not in str(error.stderr):
            raise
        return False
    return current["ref"] == ref and current["object"]["sha"] == head


def leg_main() -> None:
    repository = os.environ["GITHUB_REPOSITORY"]
    ref = os.environ["GITHUB_REF"]
    head = os.environ["GITHUB_SHA"]
    try:
        current = leg_current(repository, ref, head)
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        KeyError,
        IndexError,
        ValueError,
        OSError,
    ) as error:
        print(f"::warning::Cannot read the queue group's ref; admitting this leg: {error}")
        current = True
    if not current:
        print(f"The queue group is no longer current: {ref} no longer points at {head}")
    if destination := os.environ.get("GITHUB_OUTPUT"):
        with Path(destination).open("a") as output:
            output.write(f"current={'true' if current else 'false'}\n")


def main() -> None:
    if os.environ["GITHUB_EVENT_NAME"] != "merge_group":
        raise ValueError("Queue runner admission runs only on merge groups")
    group = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["merge_group"]
    repository = os.environ["GITHUB_REPOSITORY"]
    created = record(f"repos/{repository}/actions/runs/{os.environ['GITHUB_RUN_ID']}")["created_at"]
    deadline = datetime.fromisoformat(created).timestamp() + ADMISSION_BOUND_SECONDS
    plans: dict[tuple[int, int], set[str] | None] = {}
    bound = (repository, group["base_sha"], group["head_ref"], group["head_sha"], plans)
    while not (admission := admitted(*bound)):
        left = POLL_SECONDS if admission is None else deadline - time.time()
        if left <= 0:
            print(
                f"The {ADMISSION_BOUND_SECONDS // 60} minute admission bound since the group was created has passed;"
                " admitting this group"
            )
            return
        print("Waiting for the predecessor queue group's runner allocation", flush=True)
        time.sleep(min(POLL_SECONDS, left))
    print("The predecessor has no unassigned queue demand; admitting this group", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["leg"]:
        leg_main()
    else:
        main()
