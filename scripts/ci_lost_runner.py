import argparse
import fcntl
import json
import subprocess
import time
from collections.abc import Callable, Container
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any, cast
from urllib.parse import quote

import yaml

from scripts import ci_jobs, gate_attempt
from scripts.ci_gate_dispatch import RELEASE, SHORT_RUN
from scripts.ci_queue_retry import _api, base_name, dependents, job_names, polling_jobs

WORKFLOWS = Path(".github/workflows")
GATE = "test.yml"
MUTATION = "Mutation of "
WATCHED = {GATE: "", "proofs.yml": MUTATION, SHORT_RUN: "", RELEASE: ""}
OPEN = ("in_progress", "queued", "pending", "waiting", "requested")
RED = ("failure", "timed_out")
HOSTED_GROUP = "GitHub Actions"
ONLINE = '.runners[] | select(.status == "online") | .name'
RUNS = ".workflow_runs[]"
JOBS = ".jobs[]"
GRACE_MINUTES = 10
CONFIRM_SECONDS = 120
CANCEL_POLLS = 18
POLL_SECONDS = 10
SCALE_SET = "actions.github.com/scale-set-name"
NODE_BOUND_SECONDS = 60
CLUSTER_CONFIRM_SECONDS = 30
Source = Callable[[str], Container[str]]


def live_runners(org: str) -> set[str]:
    names = _api("--paginate", f"orgs/{org}/actions/runners?per_page=100", "--jq", ONLINE)
    return set(names.split())


class ClusterRunners:
    def __init__(
        self,
        sets: set[str],
        pods: list[dict[str, Any]],
        nodes: list[dict[str, Any]],
        now: datetime,
        bound: timedelta,
    ) -> None:
        away = {node["metadata"]["name"]: _not_ready_for(node, now) for node in nodes}
        self.sets = sets
        self.live = {pod["metadata"]["name"] for pod in pods if _alive(pod, away, bound)}
        self.kills = {pod["metadata"]["name"]: kill for pod in pods if (kill := _kill(pod))}

    def __contains__(self, name: str) -> bool:
        return name in self.live or name.rpartition("-runner-")[0].rpartition("-")[0] not in self.sets


def _not_ready_for(node: dict[str, Any], now: datetime) -> timedelta | None:
    ready = next((c for c in node["status"].get("conditions", cast(list[Any], [])) if c["type"] == "Ready"), None)
    if not ready or ready["status"] == "True":
        return None
    return now - datetime.fromisoformat(ready["lastTransitionTime"])


def _alive(pod: dict[str, Any], away: dict[str, timedelta | None], bound: timedelta) -> bool:
    node = pod["spec"].get("nodeName")
    phase = pod["status"].get("phase")
    runner = [c for c in pod["status"].get("containerStatuses", cast(list[Any], [])) if c["name"] == "runner"]
    if (node and node not in away) or phase in ("Failed", "Succeeded"):
        return False
    if any("terminated" in c["state"] for c in runner):
        return False
    down_for = away.get(node)
    return phase != "Unknown" if down_for is None else down_for < bound


def _kill(pod: dict[str, Any]) -> str | None:
    """Name the runner container's termination reason and exit code, or None while it has not terminated."""
    runner = [c for c in pod["status"].get("containerStatuses", []) if c["name"] == "runner"]
    ended = next((c["state"]["terminated"] for c in runner if "terminated" in c["state"]), None)
    if ended is None:
        return None
    return f"{ended.get('reason') or 'terminated'} exit {ended.get('exitCode')}"


def killed(lost: list[dict[str, Any]], runners: Container[str]) -> str:
    """Return the kill reasons of the lost jobs' runner pods as a reason suffix, empty when none is known."""
    kills: dict[str, str] = runners.kills if isinstance(runners, ClusterRunners) else {}
    named = [f"{job['name']} {kills[job['runner_name']]}" for job in lost if job["runner_name"] in kills]
    return f"; runner pod ended: {', '.join(named)}" if named else ""


def _kubectl(*args: str) -> list[dict[str, Any]]:
    command = ["kubectl", "get", *args, "-o", "json"]
    return json.loads(subprocess.run(command, check=True, capture_output=True, timeout=60).stdout)["items"]


def cluster_runners(_org: str) -> ClusterRunners:
    sets = {item["metadata"]["name"] for item in _kubectl("autoscalingrunnersets", "--all-namespaces")}
    pods = _kubectl("pods", "--all-namespaces", "-l", SCALE_SET)
    return ClusterRunners(sets, pods, _kubectl("nodes"), datetime.now(UTC), timedelta(seconds=NODE_BOUND_SECONDS))


def lost_jobs(
    jobs: list[dict[str, Any]], runners: Container[str], now: datetime, grace: timedelta
) -> list[dict[str, Any]]:
    return [
        job
        for job in jobs
        if job["status"] == "in_progress"
        and job.get("runner_name")
        and job["runner_name"] not in runners
        and job.get("runner_group_name") != HOSTED_GROUP
        and now - datetime.fromisoformat(job["started_at"]) >= grace
        and not _ran_every_step(job)
    ]


def _ran_every_step(job: dict[str, Any]) -> bool:
    steps = job.get("steps") or cast(list[Any], [])
    return bool(steps) and all(step["status"] == "completed" for step in steps)


def job_ids(workflow: dict[Any, Any]) -> dict[str, str]:
    return {base_name(name): job_id for job_id, name in job_names(workflow).items()}


def stalled(jobs: list[dict[str, Any]], lost: list[dict[str, Any]], workflow: dict[Any, Any]) -> tuple[bool, str]:
    if not lost:
        return False, "no job lost its runner"
    ids = job_ids(workflow)
    names = {base_name(job["name"]) for job in lost}
    waiting = cast(set[str], set()).union(*(dependents(workflow, ids[name]) for name in names if name in ids))
    blocked = {base_name(name) for name in waiting}
    for job in jobs:
        if job in lost or job["status"] == "completed":
            continue
        if job["status"] == "in_progress" and base_name(job["name"]) not in polling_jobs(workflow):
            return False, f"{job['name']} still runs on a live runner"
        if base_name(job["name"]) not in blocked:
            return False, f"{job['name']} still waits for a runner"
    return True, f"runner lost on {', '.join(job['name'] for job in lost)}"


def decide(run: dict[str, Any], jobs: list[dict[str, Any]]) -> tuple[str, str]:
    failed = [job["name"] for job in jobs if job.get("conclusion") in RED]
    if failed:
        return "cancel", f"failed on its own: {', '.join(failed)}"
    attempt = run["run_attempt"]
    if gate_on_dev(run) and gate_attempt.starts_gate(run):
        return "rerun", f"attempt {attempt} of a gate lost its runner"
    if attempt != 1:
        return "cancel", f"attempt {attempt} lost its runner again"
    return "rerun", "first attempt lost its runner"


def run_state(repo: str, run_id: int) -> dict[str, Any]:
    return json.loads(_api(f"repos/{repo}/actions/runs/{run_id}"))


def stop(repo: str, run_id: int, recovery: dict[str, Any]) -> dict[str, Any]:
    run: dict[str, Any] = {}
    for action, field in (("cancel", "cancel_requested_at"), ("force-cancel", "force_cancel_requested_at")):
        recovery[field] = datetime.now(UTC).isoformat()
        _api("-X", "POST", f"repos/{repo}/actions/runs/{run_id}/{action}")
        for _ in range(CANCEL_POLLS):
            time.sleep(POLL_SECONDS)
            run = run_state(repo, run_id)
            if run["status"] == "completed":
                recovery["completed_observed_at"] = datetime.now(UTC).isoformat()
                return run
    return run


def superseded(repo: str, run: dict[str, Any]) -> bool:
    if run.get("event") != "pull_request":
        return False
    branch = quote(run["head_branch"], safe="")
    url = f"repos/{repo}/actions/workflows/{run['workflow_id']}/runs?event=pull_request&branch={branch}&per_page=1"
    return json.loads(_api(url))["workflow_runs"][0]["id"] != run["id"]


def titled(run: dict[str, Any], start: str) -> bool:
    return str(run.get("display_title") or "").startswith(start)


def gate_on_dev(run: dict[str, Any]) -> bool:
    found = (run.get("event"), run.get("head_branch"), run.get("path"))
    return found == ("workflow_dispatch", "dev", f".github/workflows/{GATE}")


def newer_on_dev(repo: str, run: dict[str, Any]) -> list[dict[str, Any]]:
    """The runs on dev of the run's workflow and event that began after it."""
    query = f"event={run['event']}&branch=dev&per_page=100"
    listed = json.loads(_api(f"repos/{repo}/actions/workflows/{run['workflow_id']}/runs?{query}"))["workflow_runs"]
    return [found for found in listed if found["run_number"] > run["run_number"]]


def newer_gate(repo: str, run: dict[str, Any]) -> bool:
    """Whether the run is a gate on dev behind which a newer one is not finished, whose place a rerun would take."""
    return gate_on_dev(run) and any(gate["status"] != "completed" for gate in newer_on_dev(repo, run))


def newer_round(repo: str, run: dict[str, Any]) -> bool:
    """Whether the run is a dev round that a newer one, not cancelled itself, replaces: a rerun would take the waiting
    place of that round or move an image tag back."""
    dev_round = run.get("path") == f".github/workflows/{SHORT_RUN}"
    return dev_round and any(found["conclusion"] != "cancelled" for found in newer_on_dev(repo, run))


def jobs_of(repo: str, run_id: int, cached: bool = False) -> list[dict[str, Any]]:
    url = f"repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100"
    if cached:
        from scripts.swarm import github_reads

        jobs = [
            job
            for page in cast(
                list[dict[str, Any]],
                cast("Callable[..., Any]", github_reads.conditional_pages)("lost_runner.jobs", url, _api),
            )
            for job in page["jobs"]
        ]
    else:
        jobs = [json.loads(line) for line in _api("--paginate", url, "--jq", JOBS).splitlines()]
    return ci_jobs.logical(jobs, lambda: run_state(repo, run_id))


def open_runs(repo: str, workflow: str) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    for status in OPEN:
        url = f"repos/{repo}/actions/workflows/{workflow}/runs?per_page=100&status={status}"
        runs += [json.loads(line) for line in _api("--paginate", url, "--jq", RUNS).splitlines()]
    return runs


def assess(
    repo: str,
    run: dict[str, Any],
    workflow: dict[Any, Any],
    grace: timedelta,
    source: Source = live_runners,
    cached: bool = False,
) -> tuple[bool, str, list[dict[str, Any]]]:
    jobs = jobs_of(repo, run["id"], cached)
    runners = source(repo.split("/")[0])
    lost = lost_jobs(jobs, runners, datetime.now(UTC), grace)
    stuck, reason = stalled(jobs, lost, workflow)
    return stuck, reason + (killed(lost, runners) if stuck else ""), jobs


def report(run: dict[str, Any], action: str, reason: str) -> dict[str, Any]:
    return {"run": run["id"], "attempt": run["run_attempt"], "action": action, "reason": reason}


def first_look(
    repo: str, run: dict[str, Any], workflow: dict[Any, Any], grace: timedelta, source: Source = live_runners
) -> dict[str, Any] | None:
    if run["status"] == "completed":
        return report(run, "none", f"run completed with conclusion {run['conclusion']}")
    stuck, reason, _ = assess(repo, run, workflow, grace, source, cached=True)
    return None if stuck else report(run, "none", reason)


def watch(
    repo: str, run: dict[str, Any], workflow: dict[Any, Any], grace: timedelta, source: Source = live_runners
) -> dict[str, Any]:
    stuck, reason, jobs = assess(repo, run, workflow, grace, source)
    if not stuck:
        return report(run, "none", reason)
    detected_at = datetime.now(UTC).isoformat()
    action, why = decide(run, jobs)
    if run_state(repo, run["id"])["run_attempt"] != run["run_attempt"]:
        return report(run, "none", "the run was rerun meanwhile")
    if superseded(repo, run):
        return report(run, "none", "a newer run of its pull request superseded it")
    recovery = report(run, action, f"{reason}; {why}") | {
        "detected_at": detected_at,
        "force_cancel_requested_at": None,
        "completed_observed_at": None,
    }
    try:
        try:
            ended = stop(repo, run["id"], recovery)
        except subprocess.CalledProcessError:
            ended = run_state(repo, run["id"])
            if ended["status"] != "completed":
                raise
            recovery["completed_observed_at"] = datetime.now(UTC).isoformat()
            if ended["conclusion"] != "cancelled":
                return recovery | {"action": "none", "reason": "the run completed meanwhile"}
        if ended["status"] != "completed":
            return recovery | {"action": "cancel", "reason": f"{reason}; the run did not end after force cancel"}
        if action == "rerun" and newer_gate(repo, run):
            return recovery | {"action": "cancel", "reason": f"{reason}; a newer gate run is not finished"}
        if action == "rerun" and newer_round(repo, run):
            return recovery | {"action": "cancel", "reason": f"{reason}; a newer dev round replaces it"}
        if action == "rerun":
            _api("-X", "POST", f"repos/{repo}/actions/runs/{run['id']}/rerun-failed-jobs")
        return recovery
    except subprocess.SubprocessError as error:
        return recovery | {"action": "error", "reason": str(error)}


def guarded(
    step: Callable[[str, dict[str, Any], dict[Any, Any], timedelta, Source], dict[str, Any] | None],
    repo: str,
    run: dict[str, Any],
    workflow: dict[Any, Any],
    grace: timedelta,
    source: Source = live_runners,
) -> dict[str, Any] | None:
    try:
        return step(repo, run, workflow, grace, source)
    except subprocess.SubprocessError as error:
        return report(run, "error", str(error))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--workflow")
    parser.add_argument("--run-id", action="append", default=[])
    parser.add_argument("--grace-minutes", type=float)
    parser.add_argument("--cluster", action="store_true")
    parser.add_argument("--lock")
    args = parser.parse_args(argv)
    held = _hold(args.lock) if args.lock else None
    if args.lock and held is None:
        print(json.dumps({"action": "none", "reason": "another watchdog holds the lock"}))
        return 0
    source = cluster_runners if args.cluster else live_runners
    confirm = CLUSTER_CONFIRM_SECONDS if args.cluster else CONFIRM_SECONDS
    minutes = args.grace_minutes
    if minutes is None:
        minutes = 0 if args.cluster else GRACE_MINUTES
    grace = timedelta(minutes=minutes)
    if args.run_id:
        runs = [(run_state(args.repo, run_id), args.workflow or GATE) for run_id in args.run_id]
    else:
        names = [args.workflow] if args.workflow else [*WATCHED]
        runs = [
            (run, name) for name in names for run in open_runs(args.repo, name) if titled(run, WATCHED.get(name, ""))
        ]
    workflows = {name: yaml.safe_load((WORKFLOWS / name).read_text()) for _, name in runs}
    reports = cast(list[dict[str, Any]], [])
    suspects = cast(list[tuple[dict[str, Any], str]], [])
    for run, name in runs:
        found = guarded(first_look, args.repo, run, workflows[name], grace, source)
        if found:
            reports.append(found)
            print(json.dumps(found))
        else:
            suspects.append((run, name))
    if suspects:
        time.sleep(confirm)
    for run, name in suspects:
        found = guarded(watch, args.repo, run, workflows[name], grace, source)
        reports.append(cast(dict[str, Any], found))
        print(json.dumps(found))
    return 1 if any(found["action"] == "error" for found in reports) else 0


def _hold(path: str) -> IO[Any] | None:
    handle = open(path, "a")  # noqa: SIM115
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


if __name__ == "__main__":
    raise SystemExit(main())
