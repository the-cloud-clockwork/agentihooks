"""The home lab jobs outside Tests: lab-jobs.yml holds them, and each workflow calls its own one there at dev.

GitHub names the file that defines a job at the ref it was called by, so a job called at dev is dev's copy whatever tag,
branch or pull request started the run. `inline` puts each called job back in place of its call, so every grader reads
the steps it read when the job stood in its own workflow. `problems` refuses a call or a called job wired otherwise.
A workflow on main or a release tag calls dev's file until the next promotion, so the file may only gain optional inputs.
"""

import json
import re
from collections.abc import Collection, Mapping
from pathlib import PurePosixPath
from typing import Any, cast

from scripts.ci_tests_file import ADMISSION, ADMITTED, LAB_CALL, LAB_JOBS, Workflow

UNKNOWN = "unknown"
APP = frozenset({"TCC_CI_CLIENT_ID", "TCC_CI_APP_PRIVATE_KEY"})
READS: dict[str, frozenset[str]] = {
    "audit": APP,
    "prune": frozenset({"AGENTICORE_APP_ID", "AGENTICORE_APP_PRIVATE_KEY"}),
    "changelog": APP,
    "raise": APP,
}
CALLER_ONLY = ("uses", "with", "secrets")
CALLS: dict[tuple[str, str], Workflow] = {
    ("access-audit.yml", "audit"): {"uses": LAB_CALL, "with": {"job": "audit"}, "secrets": "inherit"},
    ("actions-storage.yml", "prune"): {"uses": LAB_CALL, "with": {"job": "prune"}, "secrets": "inherit"},
    ("branch-lanes.yml", "grade"): {
        "if": "${{ !github.event.deleted }}",
        "uses": LAB_CALL,
        "with": {"job": "grade"},
    },
    ("changelog.yml", "changelog"): {
        "needs": "explain",
        "permissions": {"contents": "write"},
        "uses": LAB_CALL,
        "with": {"job": "changelog", "tag": "${{ inputs.tag || '' }}"},
        "secrets": "inherit",
    },
    ("equivalence.yml", "ledger-equivalence"): {"uses": LAB_CALL, "with": {"job": "ledger-equivalence"}},
    ("proofs.yml", "queue-evidence"): {
        "if": "inputs.proof == 'queue-evidence'",
        "uses": LAB_CALL,
        "with": {"job": "queue-evidence"},
    },
    ("vm-release.yml", "raise"): {
        "if": "github.event_name != 'release' || (!github.event.release.prerelease && !github.event.release.draft)",
        "uses": LAB_CALL,
        "with": {"job": "raise", "release": "${{ inputs.release || '' }}"},
        "secrets": "inherit",
    },
}
SECRET = re.compile(r"\bsecrets\b(?:\.(\w+))?", re.IGNORECASE)


def _mapping(value: object) -> dict[Any, Any]:
    return cast("dict[Any, Any]", value) if isinstance(value, dict) else {}


def _jobs(workflow: Mapping[Any, Any]) -> dict[str, Workflow]:
    return _mapping(workflow.get("jobs"))


def _calls(job: Mapping[Any, Any]) -> bool:
    return PurePosixPath(str(job.get("uses")).partition("@")[0]).name == LAB_JOBS


def unknown(names: Collection[str]) -> Workflow:
    """Return the job that fails a call naming no job of the file, so a call that runs nothing is never green."""
    listed = json.dumps(sorted(names), separators=(",", ":"))
    return {
        "if": "${{ !contains(fromJSON('" + listed + "'), inputs.job) }}",
        "runs-on": "ubuntu-latest",
        "timeout-minutes": 1,
        "steps": [
            {
                "name": "Refuse a call that names no job of this file",
                "env": {"JOB": "${{ inputs.job }}"},
                "run": f'echo "::error::{LAB_JOBS} holds no job named $JOB"\nexit 1\n',
            }
        ],
    }


def _direct(job: Workflow, called: Mapping[str, Workflow], policy: dict[str, Any]) -> Workflow:
    from scripts.ci_runner_trust import CLASS_POOLS, selector

    target = called[job["with"]["job"]]
    admitted = ADMITTED.fullmatch(str(target["runs-on"]))
    if admitted is None:
        raise ValueError(f"{LAB_JOBS}: a called job takes its runner from the admission")
    body = {key: value for key, value in target.items() if key not in ("needs", "if")}
    body["runs-on"] = selector(policy, CLASS_POOLS[admitted[1]], trusted_reruns=True)
    return body | {key: value for key, value in job.items() if key not in CALLER_ONLY}


def inline(workflows: Mapping[str, Workflow], policy: dict[str, Any]) -> dict[str, Workflow]:
    """Return the workflows without lab-jobs.yml, each call to it replaced by the job it names."""
    called = _jobs(workflows.get(LAB_JOBS, {}))
    seen: dict[str, Workflow] = {}
    for file, workflow in workflows.items():
        jobs = _jobs(workflow)
        if any(_calls(job) for job in jobs.values()):
            direct = {name: _direct(job, called, policy) if _calls(job) else job for name, job in jobs.items()}
            workflow = {**workflow, "jobs": direct}
        if file != LAB_JOBS:
            seen[file] = workflow
    return seen


def _inputs(lab: Mapping[Any, Any]) -> dict[str, Any]:
    events = _mapping(lab.get("on", lab.get(True)))
    return _mapping(_mapping(events.get("workflow_call")).get("inputs")) if set(events) == {"workflow_call"} else {}


def _call_problem(key: tuple[str, str], job: Workflow, called: Collection[str], inputs: Collection[str]) -> str | None:
    if job != CALLS.get(key):
        return f"the call of {LAB_JOBS} differs from the one reviewed for this job"
    if job["with"]["job"] not in called or not set(job["with"]) <= set(inputs):
        return f"{LAB_JOBS} lacks the job or an input this call names"
    return None


def _job_problem(name: str, job: Workflow) -> str | None:
    if (
        job.get("needs") != ADMISSION
        or job.get("if") != f"inputs.job == '{name}'"
        or ADMITTED.fullmatch(str(job.get("runs-on"))) is None
        or {"environment", "permissions", "uses"} & set(job)
    ):
        return "a called job waits for the admission, runs by its name and is admitted"
    if frozenset(SECRET.findall(json.dumps(job))) != READS.get(name, frozenset()):
        return "a called job reads only the secrets reviewed for it"
    return None


def problems(workflows: Mapping[str, Workflow]) -> list[str]:
    """Return every call of lab-jobs.yml and every part of the file that `inline` could not stand for."""
    lab = workflows.get(LAB_JOBS, {})
    called = {name: job for name, job in _jobs(lab).items() if name not in (ADMISSION, UNKNOWN)}
    inputs = _inputs(lab)
    found = [
        f"{file}/{name}: {problem}"
        for file, workflow in workflows.items()
        for name, job in _jobs(workflow).items()
        if _calls(job) and (problem := _call_problem((file, name), job, called, inputs))
    ]
    if not lab:
        return found
    if [name for name, spec in inputs.items() if spec.get("required")] != ["job"]:
        found.append(f"{LAB_JOBS}: the file runs only when it is called, and a call must give the job alone")
    if set(lab) - {"name", "on", True, "concurrency", "jobs"}:
        found.append(f"{LAB_JOBS}: the file sets nothing a called job would hold beside its own keys")
    if _jobs(lab).get(UNKNOWN) != unknown(called):
        found.append(f"{LAB_JOBS}/{UNKNOWN}: the job that fails an unknown name differs from the reviewed one")
    return found + [
        f"{LAB_JOBS}/{name}: {problem}" for name, job in called.items() if (problem := _job_problem(name, job))
    ]
