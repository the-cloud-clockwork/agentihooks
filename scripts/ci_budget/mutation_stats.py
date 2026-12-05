import argparse
import json
import re
import statistics
import zipfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

COLLECTION = {
    "Collect one stats part for every mutation shard": "matrix",
    "Collect every stats part as a parallel process": "inline",
}
COUNTS = re.compile(r"Mutation stats cache: reused (\d+) test files; collect (\d+)")
PHASES = re.compile(r"Mutation stats phase: ([a-z ]+) (\d+\.\d+) s")
PARTS = re.compile(r"Mutation stats part: (\d+) of (\d+)")
CATEGORIES = {
    "checkout": ("checkout", "Check out", "workflow revision", "protected grader"),
    "python": ("setup-python", "setup-uv"),
    "install": ("Install dependencies", "Install the stats dependencies"),
    "auxiliary": ("nats server", "browser"),
    "selection": ("planned mutation test selection", "planned selection contract"),
    "cache": ("Restore compatible test stats", "Restore measured statistics timings"),
    "durations": ("dev durations",),
    "upload": ("Upload", "Save the merged test stats", "Keep only the test stats", "Complete job", "Post "),
}


def elapsed(start: str, end: str) -> float:
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def step_category(name: str) -> str:
    if name.startswith("Post "):
        return "upload"
    if name in COLLECTION:
        return "collection"
    return next((category for category, names in CATEGORIES.items() if any(value in name for value in names)), "other")


def phase_seconds(log: str, route: str) -> dict[str, float]:
    parts: list[dict[str, Decimal]] = [{}]
    for line in log.splitlines():
        if PARTS.search(line):
            parts.append({})
        for name, seconds in PHASES.findall(line):
            parts[-1][name] = parts[-1].get(name, Decimal()) + Decimal(seconds)
    phases: dict[str, list[Decimal]] = {}
    for totals in parts:
        for name, total in totals.items():
            phases.setdefault(name, []).append(total)
    parallel = route == "inline" and len(parts) > 2
    return {name: float(max(values) if parallel else sum(values)) for name, values in phases.items()}


def timing_row(job: dict[str, Any], log: str | None) -> tuple[dict[str, Any], str]:
    if job["status"] != "completed" or job["conclusion"] != "success":
        return {}, job.get("conclusion") or "incomplete"
    active = [step for step in job["steps"] if step["name"] in COLLECTION and step["conclusion"] == "success"]
    if not active:
        return {}, "collection skipped"
    if not job.get("started_at") or not job.get("completed_at"):
        return {}, "missing timestamps"
    if log is None:
        return {}, "missing logs"
    counts = [(int(reused), int(collected)) for reused, collected in COUNTS.findall(log)]
    route = COLLECTION[active[0]["name"]]
    phases = phase_seconds(log, route)
    if not counts and not (route == "inline" and PARTS.findall(log) == [("1", "1")] and "test run" in phases):
        return {}, "missing selection counts"
    if counts and not any(reused + collected for reused, collected in counts):
        return {}, "empty"
    start, end = job["started_at"], job["completed_at"]
    wall = elapsed(start, end)
    previous = start
    durations: dict[str, float] = {}
    for step in job["steps"]:
        if step["conclusion"] == "skipped":
            continue
        if not step.get("started_at") or not step.get("completed_at"):
            return {}, "missing step timestamps"
        if elapsed(previous, step["started_at"]) < 0:
            return {}, "overlapping steps"
        duration = elapsed(step["started_at"], step["completed_at"])
        if duration < 0 or elapsed(step["completed_at"], end) < 0:
            return {}, "invalid step boundaries"
        previous = step["completed_at"]
        category = step_category(step["name"])
        durations[category] = durations.get(category, 0) + duration
    variant = re.search(r"mutation-stats \((before|after|profile), (\d+)\)$", job["name"])
    return {
        **({"variant": variant[1], "repeat": int(variant[2])} if variant else {}),
        "job_id": job["id"],
        "run_id": job["run_id"],
        "attempt": job["run_attempt"],
        "route": route,
        "labels": job["labels"],
        "wall_seconds": wall,
        "queue_seconds": elapsed(job["created_at"], start) if job.get("created_at") else None,
        "steps_seconds": durations,
        "residual_seconds": wall - sum(durations.values()),
        "internal_collection_seconds": phases or None,
        "selectors": (
            {"reused": sum(value[0] for value in counts), "collected": sum(value[1] for value in counts)}
            if counts
            else None
        ),
    }, ""


def summarize(jobs: list[dict[str, Any]], logs: dict[str, str]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    groups: dict[tuple[int, int, str, str | None], list[float]] = {}
    for job in jobs:
        if job["name"] != "mutation-plan" and "mutation-stats (" not in job["name"]:
            continue
        row, reason = timing_row(job, logs.get(str(job["id"])))
        if reason:
            excluded.append({"job_id": job["id"], "reason": reason})
        else:
            rows.append(row)
            groups.setdefault((row["run_id"], row["attempt"], row["route"], row.get("variant")), []).append(
                row["wall_seconds"]
            )
    return {
        "complete": bool(rows) and not any(row["reason"] not in ("empty", "collection skipped") for row in excluded),
        "jobs": rows,
        "excluded": excluded,
        "groups": [
            {
                **({"variant": variant} if variant is not None else {}),
                "run_id": run,
                "attempt": attempt,
                "route": route,
                "parts": len(values),
                "median_wall_seconds": statistics.median(values),
                "max_wall_seconds": max(values),
            }
            for (run, attempt, route, variant), values in groups.items()
        ],
    }


def saved_report(metadata: Path, archive: Path) -> dict[str, Any]:
    pages = json.loads(metadata.read_text())
    jobs = [job for page in pages for job in page["jobs"]]
    if len(jobs) != pages[0]["total_count"] or len({job["id"] for job in jobs}) != len(jobs):
        raise ValueError("Incomplete or duplicate job metadata")
    if len({(job["run_id"], job["run_attempt"]) for job in jobs}) != 1:
        raise ValueError("An archive must contain one run attempt")
    logs: dict[str, str] = {}
    with zipfile.ZipFile(archive) as source:
        for job in jobs:
            name = next(
                (
                    name
                    for name in source.namelist()
                    if "/" not in name and name.endswith(f"_{job['name'].replace('/', '_')}.txt")
                ),
                None,
            )
            if name is not None:
                logs[str(job["id"])] = source.read(name).decode()
    return summarize(jobs, logs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--jobs", required=True, type=Path)
    parser.add_argument("--logs", required=True, type=Path)
    arguments = parser.parse_args()
    print(json.dumps(saved_report(arguments.jobs, arguments.logs), indent=2))
