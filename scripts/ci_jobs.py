"""The one rule that reads a job behind the protected executor under the name of the job that calls it.

GitHub lists such a call as "<job> / admission" and one "<job> / execute..." entry per recipe, all but one skipped.
`logical` folds those entries into one job named "<job>". It folds only in a run whose own GitHub record says it called
the protected executor from main, so the same names in any other run stay as they are and match no reader.
`.github/scripts/executor_jobs.cjs` holds the same rule for the promotion scripts.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

EXECUTOR = "the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main"
EXECUTOR_REF = "refs/heads/main"
ADMISSION = "admission"
CARRIER_STEP = "Run ./source/.github/actions/protected-job"
ENTRY = re.compile(r"(?P<caller>.+) / (?P<part>admission|execute(?:_[a-z]+)*)")
PAGE = 50
Job = dict[str, Any]
Key = tuple[Any, str]


def caller(name: str) -> str:
    """Return the job an executor entry's name belongs to, or the name itself; for reports, never for a decision."""
    entry = ENTRY.fullmatch(name)
    return entry["caller"] if entry else name


def attested(run: Mapping[str, Any]) -> bool:
    """Say whether GitHub's record of the run names the protected executor on main among the workflows it called."""
    return any(
        row.get("path") == EXECUTOR and row.get("ref") == EXECUTOR_REF for row in run.get("referenced_workflows") or ()
    )


def logical(jobs: Iterable[Job], read_run: Callable[[], Mapping[str, Any]]) -> list[Job]:
    """Return one run's jobs with each protected executor call folded into one job under its caller's name.

    The run is read only when an entry has the executor's form. A folded job carries `protected`: its own steps are the
    executor's, so the steps of the job it carries are not listed.
    """
    rows = list(jobs)
    folded = {key: job for key, parts in _calls(rows).items() if (job := _fold(key[1], parts)) is not None}
    if not folded or not attested(read_run()):
        return rows
    found: list[Job] = []
    placed: set[Key] = set()
    for row in rows:
        key = _key(row)
        if key is None or key not in folded:
            found.append(row)
        elif key not in placed:
            placed.add(key)
            found.append(folded[key])
    return found


def protected_job(
    read: Callable[[str], Mapping[str, Any]], repository: str, run: Mapping[str, Any], name: str
) -> Job | None:
    """Return the run's job called name when it ran behind the protected executor, else None."""
    if not attested(run):
        return None
    jobs: list[Job] = []
    page = 1
    while True:
        listed = read(f"repos/{repository}/actions/runs/{run['id']}/jobs?filter=latest&per_page={PAGE}&page={page}")
        jobs += listed["jobs"]
        if len(listed["jobs"]) < PAGE:
            break
        page += 1
    found = [job for job in logical(jobs, lambda: run) if job["name"] == name and job.get("protected")]
    return found[0] if len(found) == 1 else None


def _name(job: Mapping[str, Any]) -> str:
    return str(job.get("name") or "")


def _key(job: Mapping[str, Any]) -> Key | None:
    entry = ENTRY.fullmatch(_name(job))
    return (job.get("run_attempt"), entry["caller"]) if entry else None


def _calls(rows: list[Job]) -> dict[Key, dict[str, Job]]:
    """Group the entries of each caller by part, leaving out a caller that also lists a job no executor call has."""
    calls: dict[Key, dict[str, Job]] = {}
    refused: set[Key] = set()
    for row in rows:
        attempt, name = row.get("run_attempt"), _name(row)
        key = _key(row)
        if key is None:
            refused |= {(attempt, name), (attempt, name.rpartition(" / ")[0])}
            continue
        part = name.removeprefix(f"{key[1]} / ")
        if part in calls.setdefault(key, {}):
            refused.add(key)
        calls[key][part] = row
    return {key: parts for key, parts in calls.items() if key not in refused}


def _fold(name: str, parts: dict[str, Job]) -> Job | None:
    """Return the job the entries stand for, or None when they are not the entries of one executor call."""
    admission = parts.get(ADMISSION)
    if admission is None:
        return None
    ran = [job for part, job in parts.items() if part != ADMISSION and job.get("conclusion") != "skipped"]
    started = [job for job in ran if job.get("conclusion") != "cancelled"] or ran[:1]
    if len(started) > 1:
        return None
    shared: Job = {"name": name, "protected": True}
    if "created_at" in admission:
        shared["created_at"] = admission["created_at"]
    if admission.get("conclusion") not in (None, "success"):
        return {**admission, **shared}
    if started and admission.get("conclusion") == "success":
        return {**started[0], **shared}
    waiting: Job = {"status": "queued", "conclusion": None, "completed_at": None, "steps": []}
    runner = dict.fromkeys(("runner_id", "runner_name", "runner_group_id", "runner_group_name"))
    return {**admission, **shared, **waiting, **runner}


def planted_notice(inbox: Any) -> None:
    """Planted for the proof of issue 16698, on a branch that never lands."""
    inbox.send("sw", "ci", "planted", ref="planted-notice")
