"""The one rule that reads a job behind the protected executor under the name of the job that calls it.

GitHub lists such a call as "<job> / admission" and one "<job> / execute..." entry per recipe, all but one skipped.
`logical` folds those entries into one job named "<job>". It folds only in a run whose own GitHub record says it called
the protected executor from main, so the same names in any other run stay as they are and match no reader.
The jobs of the called Tests file, listed as "tests / <job>", are read as "<job>" under the same kind of record.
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
TESTS = re.compile(r"the-cloud-clockwork/agentihooks/\.github/workflows/tests-jobs\.yml@(?P<at>dev|[0-9a-f]{40})")
TESTS_REF = "refs/heads/dev"
TESTS_WORKFLOW = ".github/workflows/test.yml"
TESTS_PREFIX = "tests / "
GATE = "Gate — Required"
TRIGGER_ONLY = ("choose", "tests")
PAGE = 50
Job = dict[str, Any]
Key = tuple[Any, str]


def caller(name: str) -> str:
    """Return the job an executor entry's name belongs to, or the name itself; for reports, never for a decision."""
    name = name.removeprefix(TESTS_PREFIX)
    entry = ENTRY.fullmatch(name)
    return entry["caller"] if entry else name


def attested(run: Mapping[str, Any]) -> bool:
    """Say whether GitHub's record of the run names the protected executor on main among the workflows it called."""
    return any(
        row.get("path") == EXECUTOR and row.get("ref") == EXECUTOR_REF for row in run.get("referenced_workflows") or ()
    )


def calls_tests(run: Mapping[str, Any]) -> bool:
    """Say whether GitHub's record names a Tests run that called the file of its jobs, dev's copy or its own."""
    return run.get("path") == TESTS_WORKFLOW and any(
        (found := TESTS.fullmatch(str(row.get("path")))) and (found["at"] != "dev" or row.get("ref") == TESTS_REF)
        for row in run.get("referenced_workflows") or ()
    )


def _called(rows: list[Job]) -> list[Job]:
    """Return the jobs of the called Tests file under their own names, without the jobs only test.yml holds.

    A name listed twice in one attempt is no call GitHub made, so the rows stay as they are. The gate of test.yml
    stands for the called file's gate only when it refused what that one passed.
    """
    inner: dict[Key, Job] = {}
    outer: list[Job] = []
    for row in rows:
        name = _name(row)
        if not name.startswith(TESTS_PREFIX):
            outer.append(row)
            continue
        key = (row.get("run_attempt"), name.removeprefix(TESTS_PREFIX))
        if key in inner:
            return rows
        inner[key] = {**row, "name": key[1]}
    kept: list[Job] = []
    for row in outer:
        key = (row.get("run_attempt"), _name(row))
        if key[1] in TRIGGER_ONLY:
            continue
        if key not in inner:
            kept.append(row)
        elif key[1] != GATE:
            return rows
        elif row.get("status") == "completed" and row.get("conclusion") != "success":
            inner[key] = row
    return [*kept, *(row for row in inner.values() if not _admitted(row))]


def _admitted(row: Job) -> bool:
    return row.get("conclusion") == "success" and f" / {_name(row)}".endswith(" / lab-admission")


def logical(jobs: Iterable[Job], read_run: Callable[[], Mapping[str, Any]]) -> list[Job]:
    """Return one run's jobs with each protected executor call folded into one job under its caller's name.

    The run is read only when an entry has the executor's form. A folded job carries `protected`: its own steps are the
    executor's, so the steps of the job it carries are not listed.
    """
    rows = list(jobs)
    run: Mapping[str, Any] | None = None
    if any(_name(row).startswith(TESTS_PREFIX) for row in rows):
        run = read_run()
        rows = _called(rows) if calls_tests(run) else rows
    folded = {key: job for key, parts in _calls(rows).items() if (job := _fold(key[1], parts)) is not None}
    if not folded or not attested(run if run is not None else read_run()):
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
