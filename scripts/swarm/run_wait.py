"""Actions run waits: a checks wait on a run url ends with the run's conclusion, and every swarm GitHub read holds
behind one shared rate limit backoff."""

import json
import os
import re
import subprocess
from datetime import datetime, timezone
from typing import Any

from scripts import ci_jobs
from scripts.swarm import github_reads, stack
from scripts.swarm.lost_runner import home as _backoff_home
from scripts.tick.deadline import Deadline

RUN_URL = re.compile(r"https://github\.com/([^/]+/[^/]+)/actions/runs/([0-9]+)")
JOB_FAILURES = ("failure", "timed_out", "cancelled")
JOB_PAGE = 100
PROOFS = ".github/workflows/proofs.yml"
TYPE_GATE = "branch-type-gate"
SECONDARY_BACKOFF_S = 60
READ_SECONDS = 20


class Unreachable(ValueError):
    pass


class RateLimited(Unreachable):
    pass


def backing_off() -> bool:
    return _held_until() > _now()


def rate_limited(text: object) -> bool:
    return "rate limit" in str(text).lower()


def admitted_pending(target: str) -> None:
    _record({"at": _now(), "admitted_pending": target})


def _api(endpoint: str, caller: str) -> Any:
    if backing_off():
        raise RateLimited(f"gh api {endpoint}: GitHub API rate limited until {_stamp(_held_until())}")
    try:
        with github_reads.calling(caller):
            body = stack.login_source_control().download(endpoint, deadline=Deadline.after(READ_SECONDS))
    except subprocess.CalledProcessError as error:
        stderr = (error.stderr or b"").decode(errors="replace").strip()
        if rate_limited(stderr):
            until = hold(endpoint)
            raise RateLimited(f"gh api {endpoint}: GitHub API rate limited until {_stamp(until)}") from error
        raise Unreachable(f"gh api {endpoint}: {stderr or f'exited {error.returncode}'}") from error
    except (OSError, subprocess.SubprocessError) as error:
        raise Unreachable(f"gh api {endpoint}: {error}") from error
    try:
        return json.loads(body)
    except ValueError as error:
        raise Unreachable(f"gh api {endpoint}: {error}") from error


def _run(repo: str, number: str, caller: str) -> dict[str, Any]:
    return read(f"repos/{repo}/actions/runs/{number}", caller)


def read(endpoint: str, caller: str) -> dict[str, Any]:
    """One GitHub read of an Actions run or check run endpoint, through the shared run cache and backoff."""
    return github_reads.run(endpoint, _now(), lambda: _api(endpoint, caller))


def forget(*targets: str) -> None:
    """Drop the cached running read of each Actions run of ``targets``, so the next read asks GitHub."""
    for target in targets:
        repo, number = RUN_URL.findall(target)[0]
        github_reads.forget(f"repos/{repo}/actions/runs/{number}")


def learn_suite(held: dict[str, Any]) -> None:
    """Move a new checks wait ``held`` past its finished runs and keep the check suite id of the first one still going,
    so the event of its completed suite ends the wait before any timed pass has read the run; a run that cannot be read
    leaves the id to the pass."""
    forget(*targets(held))
    runs_resolution(held, "wait.declared")


def _keep_suite(held: dict[str, Any], run: dict[str, Any]) -> None:
    """Keep the check suite id of the Actions run ``run`` on the wait ``held`` when GitHub names one."""
    if run.get("check_suite_id"):
        held["suite"] = str(run["check_suite_id"])


def targets(held: dict[str, Any]) -> list[str]:
    """The Actions runs the checks wait ``held`` still waits on, the one it reads first."""
    return [held["target"], *held.get("next", [])]


def _now() -> float:
    return datetime.now().timestamp()


def _stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%H:%M:%S UTC")


def _held_until() -> float:
    try:
        until = json.loads((_backoff_home() / "github-backoff.json").read_text())["until"]
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    return until if isinstance(until, (int, float)) else 0


def _quota_reset(now: float, endpoint: str, deadline: Deadline) -> float:
    resource = "graphql" if endpoint == "graphql" else "core"
    try:
        quota = stack.login_source_control().rate_limit(deadline=deadline, resource=resource)
    except (*stack.PORT_ERRORS, TypeError):
        return now + SECONDARY_BACKOFF_S
    return quota.reset if quota.remaining == 0 and quota.reset > now else now + SECONDARY_BACKOFF_S


def hold(endpoint: str, deadline: Deadline | None = None) -> float:
    now = _now()
    until = max(_quota_reset(now, endpoint, deadline or Deadline.after(READ_SECONDS)), _held_until())
    home = _backoff_home()
    try:
        home.mkdir(parents=True, exist_ok=True)
        staged = home / f"github-backoff.json.{os.getpid()}"
        staged.write_text(json.dumps({"until": until}))
        staged.replace(home / "github-backoff.json")
    except OSError:
        pass
    _record({"at": now, "endpoint": endpoint, "until": until})
    return until


def _record(entry: dict[str, object]) -> None:
    try:
        with (_backoff_home() / "github-backoff.jsonl").open("a") as log:
            log.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def _type_gate(repo: str, number: str, caller: str) -> dict[str, Any] | None:
    """The finished type gate job of a Proofs run, whose other jobs only inform, or None."""
    try:
        jobs = read(f"repos/{repo}/actions/runs/{number}/jobs?per_page={JOB_PAGE}", caller).get("jobs", [])
    except Unreachable:
        return None
    finished = (job for job in jobs if job.get("name") == TYPE_GATE and job.get("status") == "completed")
    return next((job for job in finished if job.get("conclusion") != "skipped"), None)


def run_resolution(target: str, held: dict[str, Any] | None = None, caller: str = "waits.checks") -> str:
    """What ended the wait on the Actions run ``target``, or '' while it runs or cannot be read, read as ``caller``.
    The run's check suite id is kept on ``held``, where the hub matches the event of its completed suite."""
    repo, number = RUN_URL.findall(target)[0]
    outcome = f"checks on {target}"
    try:
        run = _run(repo, number, caller)
    except Unreachable as error:
        return f"{outcome}, missing; GitHub has no such run" if "HTTP 404" in str(error) else ""
    if held is not None:
        _keep_suite(held, run)
    if run.get("conclusion") != "success" and str(run.get("path")).startswith(PROOFS):
        run = _type_gate(repo, number, caller) or run
    if run.get("status") != "completed":
        return ""
    conclusion = run.get("conclusion")
    if conclusion == "success":
        return f"{outcome}, now green"
    if conclusion == "cancelled":
        return f"{outcome}, cancelled; dispatch the run again and wait on the new one"
    try:
        return f"{outcome}, now red; the run concluded {conclusion}{_failed_jobs(repo, number, caller)}"
    except RateLimited:
        return ""


def runs_resolution(held: dict[str, Any], caller: str = "waits.checks") -> str:
    """What ended the checks wait ``held`` on one or several Actions runs, or '' while one of them still runs, read as
    ``caller``. The outcome of a finished run is kept on ``held`` and the wait moves to its next run."""
    while outcome := run_resolution(held["target"], held, caller):
        finished = [*held.get("finished", []), outcome]
        if not held.get("next"):
            return "; ".join(finished)
        held["finished"] = finished
        held["target"], *held["next"] = held["next"]
        held.pop("suite", None)
    return ""


def _failed_jobs(repo: str, number: str, caller: str) -> str:
    try:
        endpoint = f"repos/{repo}/actions/runs/{number}/jobs?per_page={JOB_PAGE}"
        listed = _api(endpoint, caller)["jobs"]
        jobs = [*listed]
        while len(listed) == JOB_PAGE:
            listed = _api(f"{endpoint}&page={len(jobs) // JOB_PAGE + 1}", caller)["jobs"]
            jobs += listed
        failed = [
            f"{ci_jobs.caller(job['name'])} {job['conclusion']}"
            for job in jobs
            if job.get("conclusion") in JOB_FAILURES
        ]
    except RateLimited:
        raise
    except (Unreachable, KeyError, TypeError, AttributeError):
        return "; its jobs could not be read"
    return f"; failed jobs: {', '.join(failed)}" if failed else ""
