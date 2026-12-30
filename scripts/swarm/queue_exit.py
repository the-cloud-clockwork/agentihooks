import re
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from scripts import ci_jobs
from scripts.swarm import github_reads, merge_queue
from scripts.swarm.store import SwarmError

PULL = re.compile(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)")
QUEUE_BRANCH = re.compile(r"^gh-readonly-queue/.+/pr-(\d+)-[0-9a-f]+$")
CLEAN = ("success", "cancelled", "skipped", "neutral")
FAILED_JOB = ("failure", "timed_out", "startup_failure")
SUMMARY = "Queue gate summary"
PAGE = 100
PAGES = 5
JOB_PAGES = 20
ASSERTION = re.compile(r"AssertionError|FAILURES|FAILED\s|ERROR collecting|\b[1-9]\d*\s+(?:failed|errors?)\b")
INFRASTRUCTURE = re.compile(
    r"The action '[^'\n]+' has timed out after \d+ minutes\."
    r"|The runner has lost communication with the server\."
    r"|The operation was canceled\."
)
GATE = "Gate — Required"
STALE_GROUP = re.compile(
    r"queue group is no longer current(?:\nProcess completed with exit code 1\.)?(?:\nThe operation was canceled\.)?"
)
DERIVED = re.compile(r'"rerun":\s*\[\s*\],\s*"reason":\s*"failed without a runner loss signature: ([^"]+)"')
REMOVAL = (
    "query($url: URI!) { resource(url: $url) { ... on PullRequest {"
    " timelineItems(last: 1, itemTypes: [REMOVED_FROM_MERGE_QUEUE_EVENT]) {"
    " nodes { ... on RemovedFromMergeQueueEvent { createdAt reason } } } } } }"
)
TIMED_OUT = "checks_timed_out"


def _own(item: dict, number: str) -> bool:
    match = QUEUE_BRANCH.match(item["head_branch"])
    return bool(match) and match.group(1) == number


def _listed(repo: str, since: str, run) -> list[dict] | None:
    listed = []
    for page in range(1, PAGES + 1):
        path = f"repos/{repo}/actions/runs?event=merge_group&created=>={since}&per_page={PAGE}&page={page}"
        body = merge_queue.rest(path, run)
        listed += body["workflow_runs"]
        if len(listed) >= body["total_count"] or not body["workflow_runs"]:
            break
    return listed if len(listed) >= body["total_count"] else None


def _failed(repo: str, item: dict, run: Callable[..., Any]) -> bool:
    if item["conclusion"] not in CLEAN:
        return True
    if item["conclusion"] != "cancelled":
        return False
    jobs = []
    for page in range(1, JOB_PAGES + 1):
        body = merge_queue.rest(f"repos/{repo}/actions/runs/{item['id']}/jobs?per_page={PAGE}&page={page}", run)
        jobs += body["jobs"]
        if len(jobs) >= body["total_count"] or not body["jobs"]:
            break
    return len(jobs) < body["total_count"] or any(
        job["conclusion"] in FAILED_JOB and job["name"] != SUMMARY for job in ci_jobs.logical(jobs, lambda: item)
    )


def _infrastructure_log(text: str, cancelled: bool, gate: bool) -> bool:
    if ASSERTION.search(text):
        return False
    errors = [line.partition("##[error]")[2].strip() for line in text.splitlines() if "##[error]" in line]
    if gate and STALE_GROUP.fullmatch("\n".join(errors)):
        return True
    return (cancelled or bool(errors)) and all(INFRASTRUCTURE.fullmatch(error) for error in errors)


def _requeue_jobs(repo: str, item: dict[str, Any], run: Callable[..., Any]) -> list[dict[str, Any]] | None:
    jobs = list[dict[str, Any]]()
    for page in range(1, JOB_PAGES + 1):
        body = merge_queue.rest(f"repos/{repo}/actions/runs/{item['id']}/jobs?per_page={PAGE}&page={page}", run)
        jobs += body["jobs"]
        if len(jobs) >= body["total_count"]:
            return ci_jobs.logical(jobs, lambda: item)
        if not body["jobs"]:
            return None
    return None


def _failure_logs(repo: str, jobs: list[dict[str, Any]], run: Callable[..., Any]) -> dict[str, str] | None:
    logs = dict[str, str]()
    for job in jobs:
        if not job.get("id") or job["name"] in logs:
            return None
        result = github_reads.rest(
            github_reads.CALLER.get(),
            ["api", f"repos/{repo}/actions/jobs/{job['id']}/logs", "--allow-escape-sequences"],
            run=run,
            capture_output=True,
            text=True,
            timeout=merge_queue.TIMEOUT,
        )
        if result.returncode or not result.stdout:
            return None
        logs[job["name"]] = re.sub(r"\x1b\[[\d;]*m", "", result.stdout)
    return logs


def _ran(job: dict[str, Any]) -> bool:
    if job.get("runner_id") == 0 and job.get("steps") == []:
        return False
    started = job["started_at"]
    return started is not None and (job.get("completed_at") or started) >= started


def _requeue_failed(repo: str, item: dict[str, Any], run: Callable[..., Any]) -> bool:
    if item["conclusion"] in CLEAN and item["conclusion"] != "cancelled":
        return False
    if item["conclusion"] not in (*FAILED_JOB, "cancelled"):
        return True
    jobs = _requeue_jobs(repo, item, run)
    if not jobs:
        return True
    if any(job["conclusion"] not in (*CLEAN, *FAILED_JOB) for job in jobs):
        return True
    if any(job["conclusion"] == "cancelled" and "started_at" not in job for job in jobs):
        return True
    cancelled = {job["name"] for job in jobs if job["conclusion"] == "cancelled"}
    failed = [
        job
        for job in jobs
        if job["name"] != SUMMARY
        and (job["conclusion"] in FAILED_JOB or (job["conclusion"] == "cancelled" and _ran(job)))
    ]
    if not failed:
        return item["conclusion"] != "cancelled"
    logs = _failure_logs(repo, failed, run)
    if logs is None:
        return True
    direct = {name: text for name, text in logs.items() if name != "unit-lost"}
    if not direct or not all(
        _infrastructure_log(text, name in cancelled, name == GATE) for name, text in direct.items()
    ):
        return True
    if "unit-lost" in logs:
        text = logs["unit-lost"]
        cause = DERIVED.search(text)
        if ASSERTION.search(text) or not cause or cause[1] not in direct or not cause[1].startswith("unit ("):
            return True
        if any("Process completed with exit code 1." not in line for line in text.splitlines() if "##[error]" in line):
            return True
    return False


def _timed_out_without_failure(
    url: str, repo: str, item: dict[str, Any], newest_created: str, run: Callable[..., Any]
) -> bool:
    if item["conclusion"] != "cancelled":
        return False
    try:
        nodes = merge_queue.graphql(REMOVAL, {"url": url}, run)["resource"]["timelineItems"]["nodes"]
        removed = any(node["reason"] == TIMED_OUT and node["createdAt"] > newest_created for node in nodes)
    except (SwarmError, KeyError, TypeError):
        return False
    if not removed:
        return False
    jobs = _requeue_jobs(repo, item, run)
    if not jobs:
        return False
    return not any(
        job["conclusion"] not in (*CLEAN, *FAILED_JOB)
        or (job["conclusion"] in FAILED_JOB and job["name"] != SUMMARY)
        or (job["conclusion"] == "cancelled" and "started_at" not in job)
        for job in jobs
    )


def own_failures(url: str, since_ms: int, run=subprocess.run) -> list[str] | None:
    """Merge group runs on the pull request's own queue branch with a failed job since since_ms; None when not all listed."""
    repo, number = PULL.fullmatch(url).groups()
    since = datetime.fromtimestamp(since_ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    listed = _listed(repo, since, run)
    if listed is None:
        return None
    own = [item for item in listed if _own(item, number)]
    if running := [item["html_url"] for item in own if item["conclusion"] is None]:
        raise SwarmError(f"merge group runs still running: {', '.join(running)}")
    return [f"{item['name']} {item['html_url']}" for item in own if _failed(repo, item, run)]


def require_fresh(url: str, head: str, run: Callable[..., Any] = subprocess.run) -> None:
    repo, number = PULL.fullmatch(url).groups()
    since = merge_queue.rest(f"repos/{repo}/commits/{head}", run)["commit"]["committer"]["date"]
    listed = _listed(repo, since, run)
    if listed is None:
        raise SwarmError(f"could not list every merge group run since head {head} landed")
    own = [item for item in listed if _own(item, number)]
    if not own:
        return
    newest = max(own, key=lambda item: item["created_at"])
    group = newest["head_sha"]
    last = [item for item in own if item["head_sha"] == group and item["conclusion"] is not None]
    if failed := [
        f"{item['name']} {item['html_url']}"
        for item in last
        if not _timed_out_without_failure(url, repo, item, newest["created_at"], run)
        and _requeue_failed(repo, item, run)
    ]:
        raise SwarmError(
            f"head {head} failed its last merge group run ({', '.join(failed)}); push a new commit before queueing again"
        )
