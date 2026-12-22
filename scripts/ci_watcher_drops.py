import argparse
import json
from collections.abc import Callable
from functools import partial
from typing import Any

from scripts import ci_jobs
from scripts.ci_queue_retry import _api

REPO = "the-cloud-clockwork/agentihooks"
WATCHER = "queue-fail-fast"
GATE = "Gate — Required"
REBUILT = "queue group is no longer current"
FAILED_RUNS = '.workflow_runs[] | select(.conclusion != "success") | .id'


def classify(jobs: list[dict[str, Any]], notes: Callable[[int], list[str]]) -> str | None:
    red: dict[str, dict[str, Any]] = {
        job["name"]: job for job in jobs if job.get("conclusion") not in ("success", "skipped")
    }
    if any(job["name"] == "Queue gate summary" for job in jobs):
        watcher = GATE
        if watcher not in red or set(red) - {GATE, "Queue gate summary"}:
            return None
    else:
        watcher = WATCHER
        if set(red) != {WATCHER, GATE}:
            return None
    return "rebuild" if any(REBUILT in note for note in notes(red[watcher]["id"])) else "drop"


def _record(api: Callable[..., str], url: str) -> dict[str, Any]:
    return json.loads(api(url))


def count(repo: str, day: str, api: Callable[..., str]) -> dict[str, Any]:
    found: dict[str, Any] = {"day": day, "drops": [], "rebuilds": []}

    def notes(job_id: int) -> list[str]:
        return [note["message"] for note in json.loads(api(f"repos/{repo}/check-runs/{job_id}/annotations"))]

    runs = f"repos/{repo}/actions/workflows/test.yml/runs?event=merge_group&created={day}&per_page=100"
    for run_id in api("--paginate", runs, "--jq", FAILED_RUNS).split():
        url = f"repos/{repo}/actions/runs/{run_id}"
        listed = api("--paginate", f"{url}/jobs?per_page=100", "--jq", ".jobs[]")
        jobs = [json.loads(line) for line in listed.splitlines() if line]
        if kind := classify(ci_jobs.logical(jobs, partial(_record, api, url)), notes):
            found[f"{kind}s"].append(int(run_id))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("day")
    args = parser.parse_args(argv)
    print(json.dumps(count(REPO, args.day, _api)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
