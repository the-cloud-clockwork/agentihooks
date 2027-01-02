"""Actions run waits: a checks wait on a run url ends with the run's conclusion, and every swarm GitHub read holds
behind one shared rate limit backoff."""

import json
import re
import subprocess
import time
from datetime import datetime, timezone
from typing import Any

from scripts import ci_jobs
from scripts.aicode_tokens import atomic_write
from scripts.platform_compat import file_lock
from scripts.swarm import github_reads, stack
from scripts.swarm.lost_runner import home as _backoff_home
from scripts.tick.deadline import Deadline

RUN_URL = re.compile(r"https://github\.com/([^/]+/[^/]+)/actions/runs/([0-9]+)")
JOB_FAILURES = ("failure", "timed_out", "cancelled")
JOB_PAGE = 100
PROOFS = ".github/workflows/proofs.yml"
TESTS = ".github/workflows/test.yml"
SELECTION = "select"
SELECTION_FAILURES = ("failure", "timed_out")
EXIT_NOTE = "Process completed with exit code"
TYPE_GATE = "branch-type-gate"
STATIC_JOBS = ("branch-dead-code", "branch-own-rules")
HOLD_STEP = "Hold the landing on a new finding"
STATIC_GRACE_S = 300
FINDING_CHARS = 200
SECONDARY_BACKOFF_S = 60
PAUSE_LOCK_TRIES = 50
PAUSE_LOCK_RETRY_S = 0.02
READ_SECONDS = 20


class Unreachable(ValueError):
    pass


class RateLimited(Unreachable):
    pass


class Unfinished(ValueError):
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
    from scripts import github_response

    resource = "graphql" if endpoint == "graphql" else "core"
    if until := github_response.reset(github_response.latest(endpoint), now):
        return until
    try:
        quota = stack.login_source_control().rate_limit(deadline=deadline, resource=resource)
    except (*stack.PORT_ERRORS, TypeError):
        return now + SECONDARY_BACKOFF_S
    return quota.reset if quota.remaining == 0 and quota.reset > now else now + SECONDARY_BACKOFF_S


def hold(endpoint: str, deadline: Deadline | None = None) -> float:
    now = _now()
    until = _save_pause(_quota_reset(now, endpoint, deadline or Deadline.after(READ_SECONDS)))
    _record({"at": now, "endpoint": endpoint, "until": until})
    return until


def _save_pause(until: float) -> float:
    """Keep the longer of the saved pause and until, compared and saved under the pause lock, and return it. A lock
    that stays taken for about a second is passed over, so a stopped process never holds up the others."""
    for _ in range(PAUSE_LOCK_TRIES):
        try:
            with file_lock(_backoff_home() / "github-backoff.lock", blocking=False):
                return _keep_longer(until)
        except BlockingIOError:
            time.sleep(PAUSE_LOCK_RETRY_S)
        except OSError:
            break
    return _keep_longer(until)


def _keep_longer(until: float) -> float:
    until = max(until, _held_until())
    home = _backoff_home()
    try:
        home.mkdir(parents=True, exist_ok=True)
        atomic_write(home / "github-backoff.json", json.dumps({"until": until}).encode(), 0o600)
    except OSError:
        pass
    return until


def _record(entry: dict[str, object]) -> None:
    try:
        with (_backoff_home() / "github-backoff.jsonl").open("a") as log:
            log.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def _holds(job: dict[str, Any]) -> bool:
    """Whether a static job of the type proof failed for a new finding, not for a lost runner or a failed download."""
    steps: list[dict[str, Any]] = job.get("steps") or []
    return any(step.get("name") == HOLD_STEP and step.get("conclusion") == "failure" for step in steps)


def _ended(job: dict[str, Any]) -> float:
    try:
        return datetime.fromisoformat(job["completed_at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return 0


def _proof_result(
    repo: str, number: str, caller: str, run: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """What a type proof ``run`` stands at with its static jobs a new finding holds: its finished type gate, a failure
    when one is held, or still going while a static job is, at most STATIC_GRACE_S past the type gate. Any other run
    stands at itself. A finished run is judged by its jobs as GitHub has them now, never by a cached read."""
    fetch = _api if run.get("status") == "completed" else read
    try:
        listed: dict[str, Any] = fetch(f"repos/{repo}/actions/runs/{number}/jobs?per_page={JOB_PAGE}", caller)
    except Unreachable:
        return run, []
    jobs: list[dict[str, Any]] = listed.get("jobs", [])
    if run.get("display_title", "").startswith("Landing proof of ") or any(
        job.get("name") == "landing" and job.get("conclusion") != "skipped" for job in jobs
    ):
        return run, [job for job in jobs if job.get("name") in STATIC_JOBS and _holds(job)]
    finished = [job for job in jobs if job.get("name") == TYPE_GATE and job.get("status") == "completed"]
    gate = next((job for job in finished if job.get("conclusion") != "skipped"), None)
    if gate is None:
        return run, []
    static = [job for job in jobs if job.get("name") in STATIC_JOBS]
    if any(job.get("status") != "completed" for job in static) and _now() - _ended(gate) < STATIC_GRACE_S:
        return {"status": "in_progress"}, []
    held = [job for job in static if _holds(job)]
    return {**gate, "conclusion": "failure"} if held else gate, held


def _findings(repo: str, held: list[dict[str, Any]], caller: str) -> list[tuple[str, str]]:
    """The file and the text, which names file, line and rule, of each finding the ``held`` static jobs annotated."""
    endpoints = [f"repos/{repo}/check-runs/{job['id']}/annotations?per_page={JOB_PAGE}" for job in held]
    notes: list[dict[str, Any]] = [note for endpoint in endpoints for note in _api(endpoint, caller)]
    named = [note for note in notes if note.get("annotation_level") == "failure" and note.get("title")]
    return [(note["path"], note["message"][:FINDING_CHARS]) for note in named]


def static_findings(target: str, caller: str) -> tuple[str, list[tuple[str, str]]]:
    """The commit the type proof ``target`` graded and the file and text of each new finding that holds it. Raises
    Unfinished when none holds it yet and a static job still goes."""
    if not (named := RUN_URL.fullmatch(target)):
        return "", []
    repo, number = named.groups()
    endpoint = f"repos/{repo}/actions/runs/{number}/jobs?per_page={JOB_PAGE}"
    jobs: list[dict[str, Any]] = _api(endpoint, caller)["jobs"]
    held = [job for job in jobs if _holds(job)]
    if not held and any(job.get("name") in STATIC_JOBS and job.get("status") != "completed" for job in jobs):
        raise Unfinished(target)
    return (held[0]["head_sha"], _findings(repo, held, caller)) if held else ("", [])


def _red_selection(repo: str, number: str, caller: str, run: dict[str, Any]) -> str:
    """Why the Tests ``run`` a branch started by hand is red while it still goes: its test selection failed, with the
    reason the job annotated. '' for a run of dev, any other workflow, and a selection not failed or not readable."""
    started = run.get("event") == "workflow_dispatch" and str(run.get("path")).startswith(TESTS)
    if not started or run.get("head_branch") == "dev" or run.get("status") == "completed":
        return ""
    try:
        listed = read(f"repos/{repo}/actions/runs/{number}/jobs?per_page={JOB_PAGE}", caller)
    except Unreachable:
        return ""
    jobs: list[dict[str, Any]] = listed.get("jobs", [])
    failed = [job for job in jobs if job.get("name") == SELECTION and job.get("conclusion") in SELECTION_FAILURES]
    if not failed:
        return ""
    red = "its test selection failed while other jobs still run"
    try:
        notes = _api(f"repos/{repo}/check-runs/{failed[0]['id']}/annotations?per_page={JOB_PAGE}", caller)
        errors = [note["message"] for note in notes if note.get("annotation_level") == "failure"]
    except RateLimited:
        raise
    except (Unreachable, KeyError, TypeError, AttributeError):
        errors = []
    reasons = [text for text in errors if not text.startswith(EXIT_NOTE)]
    return f"{red}: {' | '.join(reasons)}" if reasons else f"{red}; its reason could not be read"


def _held_by(repo: str, held: list[dict[str, Any]], caller: str) -> str:
    if not held:
        return ""
    texts: list[str] = []
    try:
        texts += [text for _, text in _findings(repo, held, caller)]
    except RateLimited:
        raise
    except (Unreachable, KeyError, TypeError, AttributeError):
        pass
    return f"; new findings: {' | '.join(texts)}" if texts else "; its findings could not be read"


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
    try:
        if red := _red_selection(repo, number, caller, run):
            return f"{outcome}, now red; {red}"
    except RateLimited:
        return ""
    static: list[dict[str, Any]] = []
    if run.get("conclusion") != "success" and str(run.get("path")).startswith(PROOFS):
        run, static = _proof_result(repo, number, caller, run)
    if run.get("status") != "completed":
        return ""
    conclusion = run.get("conclusion")
    if conclusion == "success":
        return f"{outcome}, now green"
    if conclusion == "cancelled":
        return f"{outcome}, cancelled; dispatch the run again and wait on the new one"
    try:
        why = _failed_jobs(repo, number, caller) + _held_by(repo, static, caller)
        return f"{outcome}, now red; the run concluded {conclusion}{why}"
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
