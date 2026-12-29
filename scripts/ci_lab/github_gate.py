import time
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Protocol

from scripts.ci_gate_dispatch import graded_head
from scripts.ci_lab.manifests import Actions, FetchRefused

OUTPUT = "github-gate-results"
RECOVERY = frozenset({"unit-lost", "unit-rerun"})
RUNS = "actions/workflows/test.yml/runs?branch=dev&event=workflow_dispatch&per_page=100"


class API(Protocol):
    def json(self, path: str) -> dict[str, Any]: ...


def expected(workflows: Mapping[str, Any], authoritative: Collection[str]) -> tuple[str, ...]:
    jobs = workflows.get("test.yml", {}).get("jobs", {})
    needed = jobs.get("gate-required", {}).get("needs", ())
    names = (needed,) if isinstance(needed, str) else needed
    return tuple(sorted(set(names) - set(authoritative) - RECOVERY))


def conclusion(results: Mapping[str, str]) -> str | None:
    values = [value for name, value in results.items() if not name.startswith("_")]
    if not values or "pending" in values:
        return None
    return "success" if all(value == "success" for value in values) else "failure"


def text(results: Mapping[str, str]) -> str:
    if not results:
        return ""
    rows = [f"{name}: {result}" for name, result in sorted(results.items()) if not name.startswith("_")]
    return "\nGitHub gate results " + results.get("_run", "(no matching run)") + ":\n" + "\n".join(rows)


def _result(jobs: Sequence[Mapping[str, Any]], completed: bool) -> str:
    if not jobs:
        return "missing" if completed else "pending"
    if any(job.get("status") != "completed" for job in jobs):
        return "pending"
    values = [job.get("conclusion") for job in jobs]
    for bad in ("failure", "cancelled", "timed_out", "action_required", "neutral", None):
        if bad in values:
            return str(bad or "missing")
    if all(value == "skipped" for value in values):
        return "skipped"
    if any(job.get("conclusion") == "skipped" and " / " not in job["name"] for job in jobs):
        return "skipped"
    return "success" if all(value in ("success", "skipped") for value in values) else "failure"


class Reader:
    def __init__(self, api: Callable[[str], API] = Actions) -> None:
        self.api = api

    def __call__(self, repo: str, head: str, names: tuple[str, ...]) -> dict[str, str]:
        api = self.api(repo)
        runs: list[dict[str, Any]] = []
        for page in range(1, 11):
            listed = api.json(f"{RUNS}&page={page}")["workflow_runs"]
            runs = [
                run
                for run in listed
                if run.get("event") == "workflow_dispatch"
                and run.get("head_branch") == "dev"
                and graded_head(run) == head
            ]
            if runs or len(listed) < 100:
                break
        if not runs:
            return dict.fromkeys(names, "missing")
        run = max(runs, key=lambda row: row["id"])
        jobs: list[dict[str, Any]] = []
        page = 1
        while True:
            listed = api.json(f"actions/runs/{run['id']}/jobs?filter=latest&per_page=100&page={page}")["jobs"]
            jobs.extend(listed)
            if len(listed) < 100:
                break
            page += 1
        results = {
            name: _result(
                [job for job in jobs if job["name"] == name or job["name"].startswith((name + " (", name + " / "))],
                run["status"] == "completed",
            )
            for name in names
        }
        return {**results, "_run": str(run["html_url"])}


class Background:
    def __init__(self, reader: Reader | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.reader = reader or Reader()
        self.clock = clock
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.pending: dict[tuple[str, str, tuple[str, ...]], tuple[float, Future[dict[str, str]]]] = {}

    def __call__(self, repo: str, head: str, names: tuple[str, ...]) -> dict[str, str] | None:
        key = (repo, head, names)
        now = self.clock()
        self.pending = {
            each: entry
            for each, entry in self.pending.items()
            if each == key or not entry[1].done() or now - entry[0] < 30
        }
        if key not in self.pending:
            if len(self.pending) < 64:
                self.pending[key] = (now, self.pool.submit(self.reader, repo, head, names))
            return None
        started, future = self.pending[key]
        if not future.done():
            return None
        try:
            results = future.result()
        except (FetchRefused, OSError, ValueError, KeyError) as error:
            results = {**dict.fromkeys(names, "unavailable"), "_error": type(error).__name__}
        if conclusion(results) is not None or now - started >= 30:
            del self.pending[key]
        return results
