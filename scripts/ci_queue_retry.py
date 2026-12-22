import argparse
import json
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode

from scripts import ci_jobs
from scripts.ci_budget import rate_limit
from scripts.swarm import queue_admission

gh_api = cast("Callable[..., subprocess.CompletedProcess[Any]]", rate_limit.gh_api)

SHARD = "unit"
RERUN = "unit rerun"
WORKFLOW = Path(".github/workflows/test.yml")
CARRIED_JOBS = Path(".github/jobs")
CARRIED_JOB = re.compile(r'"job":\s*"([a-z0-9-]+/[a-z0-9_-]+)"')
UNREADABLE_LOG = "The job log could not be read"
RUNNER_LOSS = re.compile(
    r"The runner has received a shutdown signal"
    r"|lost communication with the server"
    r"|The job was not acquired by Runner"
    r"|" + re.escape(UNREADABLE_LOG)
)
FAILED_RESULT = re.compile(r"^(?:\S+Z )?(?:\x1b\[[\d;]*m)*=+ .*?\b[1-9]\d* (?:failed|errors?)\b.*? in [\d.]+s\b", re.M)
STEP_TIMED_OUT = re.compile(r"The action '.+' has timed out after ")
STEP_EXITED = re.compile(
    r"(?:Process completed with exit code (?:[1-9]|[1-9]\d|1[01]\d|12[0-7])\.|" + STEP_TIMED_OUT.pattern + ")"
)
QUEUE_BRANCH = re.compile(r"^gh-readonly-queue/.+/pr-(\d+)-[0-9a-f]+$")
RUN_PAGE_SIZE = 100
RUN_PAGES = 10


def base_name(job_name: str) -> str:
    return job_name.split(" (")[0].strip()


def runner_lost(text: str) -> bool:
    return bool(RUNNER_LOSS.search(text)) and not (FAILED_RESULT.search(text) or STEP_TIMED_OUT.search(text))


def job_names(workflow: dict[Any, Any]) -> dict[str, str]:
    names = {job_id: spec.get("name", job_id) for job_id, spec in workflow["jobs"].items()}
    if (
        names.get("gate-required")
        == "${{ github.event_name == 'merge_group' && 'Queue gate summary' || 'Gate — Required' }}"
        and names.get("queue-fail-fast")
        == "${{ github.event_name == 'merge_group' && 'Gate — Required' || 'queue-fail-fast' }}"
    ):
        names.update({"gate-required": "Queue gate summary", "queue-fail-fast": "Gate — Required"})
    return names


def job_steps(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the job's steps, read from its composite when the protected executor carries it."""
    if spec.get("uses") != ci_jobs.EXECUTOR:
        return spec.get("steps", [])
    import yaml

    carried = CARRIED_JOB.search(spec["with"]["command"])
    if carried is None:
        return []
    return yaml.safe_load((CARRIED_JOBS / carried[1] / "action.yml").read_text())["runs"]["steps"]


def polling_jobs(workflow: dict[Any, Any]) -> set[str]:
    names = job_names(workflow)
    return {
        names[job_id]
        for job_id, spec in workflow["jobs"].items()
        if any(
            "python -m scripts.ci_gate_shards" in step.get("run", "")
            or "python3 -m scripts.ci_gate_queue" in step.get("run", "")
            for step in job_steps(spec)
        )
    }


def dependents(workflow: dict[Any, Any], root: str = SHARD) -> set[str]:
    jobs = workflow["jobs"]
    names = job_names(workflow)
    polling = polling_jobs(workflow)

    def needs(job_id: str) -> set[str]:
        value = jobs[job_id].get("needs", [])
        required = {value} if isinstance(value, str) else set(value)
        return required | ({SHARD, "unit-rerun"} if names[job_id] in polling else set())

    found: set[str] = set()
    for _ in jobs:
        found.update({job_id for job_id in jobs if needs(job_id) & (found | {root})})
    return {names[job_id] for job_id in found}


def decide(run: dict[str, Any], failed: list[dict[str, Any]], workflow: dict[Any, Any]) -> tuple[bool, str]:
    if run.get("event") != "merge_group" or run.get("conclusion") not in ("failure", "cancelled"):
        return False, "not a failed merge group run"
    if run.get("run_attempt") != 1:
        return False, f"attempt {run.get('run_attempt')} already ran"
    if reran := [job["name"] for job in failed if base_name(job["name"]) == RERUN]:
        return False, f"failed again on its in-run rerun: {', '.join(reran)}"
    downstream = dependents(workflow)
    shards = [job for job in failed if base_name(job["name"]) == SHARD]
    others = [job["name"] for job in failed if base_name(job["name"]) not in downstream | {SHARD}]
    if others:
        return False, f"failed outside the unit shards: {', '.join(others)}"
    if not shards:
        return False, "no unit shard failed"
    kept = [job["name"] for job in shards if not runner_lost(job["text"])]
    if kept:
        return False, f"failed without a runner loss signature: {', '.join(kept)}"
    return True, f"runner lost on {', '.join(job['name'] for job in shards)}"


def _api(*args: str) -> str:
    return cast(str, gh_api(list(args), timeout=120, text=True).stdout)


def log_errors(repo: str, job_id: int) -> list[str]:
    text = _api(f"repos/{repo}/actions/jobs/{job_id}/logs", "--allow-escape-sequences")
    return [line for line in text.splitlines() if "##[error]" in line or FAILED_RESULT.search(line)]


def job_text(repo: str, job_id: int, log: bool) -> str:
    notes = [note["message"] for note in json.loads(_api(f"repos/{repo}/check-runs/{job_id}/annotations"))]
    if log:
        try:
            notes += log_errors(repo, job_id)
        except subprocess.CalledProcessError:
            if not any(STEP_EXITED.search(note) for note in notes):
                notes.append(UNREADABLE_LOG)
    return "\n".join(notes)


def failed_jobs(repo: str, run_id: int) -> list[dict[str, Any]]:
    url = f"repos/{repo}/actions/runs/{run_id}"
    listed = json.loads(_api(f"{url}/jobs?filter=latest&per_page={RUN_PAGE_SIZE}"))
    jobs, total = listed["jobs"], listed["total_count"]
    while len(listed["jobs"]) == RUN_PAGE_SIZE and len(jobs) < total:
        page = len(jobs) // RUN_PAGE_SIZE + 1
        listed = json.loads(_api(f"{url}/jobs?filter=latest&per_page={RUN_PAGE_SIZE}&page={page}"))
        jobs += listed["jobs"]
    failed: list[dict[str, Any]] = []
    for job in ci_jobs.logical(jobs, lambda: json.loads(_api(url))):
        shard = base_name(job["name"]) == SHARD
        if job["conclusion"] not in ("failure", "timed_out") and not (shard and job["conclusion"] == "cancelled"):
            continue
        text = job_text(repo, job["id"], shard)
        if job["conclusion"] == "cancelled" and not (runner_lost(text) or FAILED_RESULT.search(text)):
            continue
        failed.append({"name": job["name"], "text": text})
    unlisted = total - len(jobs)
    if unlisted > 0:
        failed.append({"name": f"{unlisted} unlisted jobs", "text": ""})
    return failed


def pull_number(run: dict[str, Any]) -> int | None:
    match = QUEUE_BRANCH.search(str(run.get("head_branch")))
    return int(match.group(1)) if match else None


def requeue(pull: dict[str, Any]) -> tuple[bool, str]:
    if pull.get("state") != "OPEN" or pull.get("isInMergeQueue"):
        return False, "pull request is not open outside the queue"
    head_at = pull["commits"]["nodes"][-1]["commit"]["committedDate"]
    since_head = [event for event in pull["timelineItems"]["nodes"] if event["createdAt"] >= head_at]
    if since_head and since_head[-1]["reason"] != "failed_checks":
        return False, f"head last left the queue for {since_head[-1]['reason']}"
    removals = [event for event in since_head if event["reason"] == "failed_checks"]
    if len(removals) > 1:
        return False, f"head already left the queue {len(removals)} times on failed checks"
    return True, "first failed checks removal of this head"


def pull_state(repo: str, number: int) -> dict[str, Any]:
    owner, name = repo.split("/")
    query = (
        f'query{{repository(owner:"{owner}",name:"{name}"){{pullRequest(number:{number}){{'
        "id state isInMergeQueue commits(last:1){nodes{commit{oid committedDate}}} "
        "timelineItems(last:100,itemTypes:[REMOVED_FROM_MERGE_QUEUE_EVENT])"
        "{nodes{... on RemovedFromMergeQueueEvent{createdAt reason}}}}}}"
    )
    return json.loads(_api("graphql", "-f", f"query={query}"))["data"]["repository"]["pullRequest"]


def run_for_pull(repo: str, number: int, since: str) -> dict[str, Any] | None:
    for page in range(1, RUN_PAGES + 1):
        query = urlencode({"event": "merge_group", "created": f">={since}", "per_page": RUN_PAGE_SIZE, "page": page})
        inventory = json.loads(_api(f"repos/{repo}/actions/workflows/test.yml/runs?{query}"))
        runs = inventory["workflow_runs"]
        if matching := [run for run in runs if pull_number(run) == number]:
            return max(matching, key=lambda run: run["id"])
        if not runs or page * RUN_PAGE_SIZE >= inventory["total_count"]:
            break
    return None


def enqueue(repo: str, number: int, head: str) -> dict[str, Any]:
    pull = pull_state(repo, number)
    if pull["state"] != "OPEN" or pull["isInMergeQueue"]:
        return {"queued": pull["isInMergeQueue"]}
    if pull["commits"]["nodes"][-1]["commit"]["oid"] != head:
        return {"waiting": "pull request head moved"}
    url = f"https://github.com/{repo}/pull/{number}"

    def graph(query: str, variables: dict[str, str]) -> dict[str, Any]:
        flags = [part for key, value in variables.items() for part in ("-f", f"{key}={value}")]
        return json.loads(_api("graphql", "-f", f"query={query}", *flags))["data"]

    mutation = """mutation($id: ID!, $head: GitObjectID!) {
        enqueuePullRequest(input: {pullRequestId: $id, expectedHeadOid: $head}) { mergeQueueEntry { id } }
    }"""
    return queue_admission.enqueue(
        lambda: queue_admission.building(graph, url),
        lambda: graph(mutation, {"id": pull["id"], "head": head}),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--run-id", type=int)
    source.add_argument("--pull", type=int)
    parser.add_argument("--enqueue", action="store_true")
    parser.add_argument("--head")
    args = parser.parse_args(argv)
    if args.enqueue:
        if args.pull is None or not args.head:
            parser.error("--enqueue requires --pull and --head")
        print(json.dumps(enqueue(args.repo, args.pull, args.head)))
        return 0
    import yaml

    pull = None
    if args.pull is not None:
        pull = pull_state(args.repo, args.pull)
        since = pull["commits"]["nodes"][-1]["commit"]["committedDate"]
        run = run_for_pull(args.repo, args.pull, since) or {}
    else:
        run = json.loads(_api(f"repos/{args.repo}/actions/runs/{args.run_id}"))
    run_id = args.run_id if args.run_id is not None else run.get("id")
    number = args.pull if args.pull is not None else pull_number(run)
    retry, reason = (
        decide(run, failed_jobs(args.repo, cast(int, run_id)), yaml.safe_load(WORKFLOW.read_text()))
        if run
        else (False, "no merge group run for this pull request head")
    )
    if retry and number is None:
        retry, reason = False, f"no pull request in queue branch {run.get('head_branch')}"
    node = head = ""
    waiting = False
    if retry:
        if pull is None:
            pull = pull_state(args.repo, cast(int, number))
        waiting = bool(pull.get("isInMergeQueue"))
        allowed, why = requeue(pull)
        retry, reason = allowed, f"{reason}; {why}"
        if retry:
            node, head = pull["id"], pull["commits"]["nodes"][-1]["commit"]["oid"]
    print(json.dumps({"run": run_id, "pull": number, "requeue": retry, "waiting": waiting, "reason": reason}))
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a") as handle:
            handle.write(
                f"requeue={str(retry).lower()}\nwaiting={str(waiting).lower()}\npull={number or ''}\nnode={node}\nhead={head}\n"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
