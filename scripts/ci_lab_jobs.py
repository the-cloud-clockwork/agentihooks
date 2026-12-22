"""The home lab jobs outside Tests: lab-jobs.yml holds them, and each workflow calls its own one there at dev.

GitHub names the file that defines a job at the ref it was called by, so a job called at dev is dev's copy whatever tag,
branch or pull request started the run. `inline` puts each called job back in place of its call, so every grader reads
the steps it read when the job stood in its own workflow. `problems` refuses a call or a called job wired otherwise.
"""

import json
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

from scripts.ci_tests_file import ADMISSION, ADMITTED, FOLDER, LAB_JOBS, REPOSITORY, Workflow, events, jobs_of

CALL = f"{REPOSITORY}/{FOLDER}/{LAB_JOBS}@dev"
INPUTS = frozenset({"job", "tag", "release"})
CALLER_ONLY = ("uses", "with", "secrets")


def _calls(job: Mapping[Any, Any]) -> bool:
    return PurePosixPath(str(job.get("uses")).partition("@")[0]).name == LAB_JOBS


def _direct(job: Workflow, called: Mapping[str, Workflow], policy: dict[str, Any]) -> Workflow:
    from scripts.ci_runner_trust import CLASS_POOLS, selector

    target = called[job["with"]["job"]]
    admitted = ADMITTED.fullmatch(str(target["runs-on"]))
    if admitted is None:
        raise ValueError(f"{LAB_JOBS}: a called job takes its runner from the admission")
    body = {key: value for key, value in target.items() if key not in ("needs", "if")}
    body["runs-on"] = selector(policy, CLASS_POOLS[admitted[1]], trusted_reruns=True)
    return {**body, **{key: value for key, value in job.items() if key not in CALLER_ONLY}}


def inline(workflows: Mapping[str, Workflow], policy: dict[str, Any]) -> dict[str, Workflow]:
    """Return the workflows without lab-jobs.yml, each call to it replaced by the job it names."""
    called = jobs_of(workflows.get(LAB_JOBS, {}))
    seen: dict[str, Workflow] = {}
    for file, workflow in workflows.items():
        jobs = jobs_of(workflow)
        if any(job.get("uses") == CALL for job in jobs.values()):
            direct = {
                name: _direct(job, called, policy) if job.get("uses") == CALL else job for name, job in jobs.items()
            }
            workflow = {**workflow, "jobs": direct}
        if file != LAB_JOBS:
            seen[file] = workflow
    return seen


def _call_problem(job: Workflow, called: Mapping[str, Workflow]) -> str | None:
    if job["uses"] != CALL:
        return f"the home lab jobs are called only at {CALL}"
    inputs = job.get("with")
    if not isinstance(inputs, dict) or not {"job"} <= set(inputs) <= INPUTS or inputs["job"] not in called:
        return f"the call names one job of {LAB_JOBS} and at most its tag or release"
    holds = "secrets." in json.dumps(called[inputs["job"]])
    if job.get("secrets") != ("inherit" if holds else None):
        return "the call passes secrets exactly when the job it names reads one"
    return None


def problems(workflows: Mapping[str, Workflow]) -> list[str]:
    """Return every call of lab-jobs.yml and every job in it that `inline` could not stand for."""
    lab = workflows.get(LAB_JOBS)
    called = {name: job for name, job in jobs_of(lab or {}).items() if name != ADMISSION}
    found = [
        f"{file}/{name}: {problem}"
        for file, workflow in workflows.items()
        for name, job in jobs_of(workflow).items()
        if _calls(job) and (problem := _call_problem(job, called))
    ]
    if lab is None:
        return found
    if set(events(lab)) != {"workflow_call"}:
        found.append(f"{LAB_JOBS}: the file runs only when it is called")
    if set(lab) - {"name", "on", True, "concurrency", "jobs"}:
        found.append(f"{LAB_JOBS}: the file sets nothing a called job would hold beside its own keys")
    for name, job in called.items():
        if (
            job.get("needs") != ADMISSION
            or job.get("if") != f"inputs.job == '{name}'"
            or ADMITTED.fullmatch(str(job.get("runs-on"))) is None
            or "permissions" in job
        ):
            found.append(f"{LAB_JOBS}/{name}: a called job waits for the admission, runs by its name and is admitted")
    return found
