import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from scripts import ci_jobs
from scripts.ci_budget import rate_limit

gh_api = cast("Callable[..., subprocess.CompletedProcess[Any]]", rate_limit.gh_api)

SHARD = "unit"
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
