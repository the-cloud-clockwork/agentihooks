"""The Tests workflow in two files: test.yml holds the triggers and the required check, tests-jobs.yml holds the jobs.

test.yml calls tests-jobs.yml at dev, so the jobs that may reach a home lab runner come from a protected branch. A graded
commit whose copy of the called files differs from dev's runs its own copy instead, which admission keeps on GitHub
runners. `choose` picks the copy, and the admission inside the called files refuses a wrong pick with `differing`.
`view` gives graders and tests the one workflow the two files stand for, without the admission wiring.
"""

import argparse
import json
import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

REPOSITORY = "the-cloud-clockwork/agentihooks"
FOLDER = ".github/workflows"
TRIGGER = "test.yml"
JOBS = "tests-jobs.yml"
LAB_JOBS = "lab-jobs.yml"
ADMISSION = "lab-admission"
POOLS = ("light", "standard", "batch")
DEV_CALL = f"{REPOSITORY}/{FOLDER}/{JOBS}@dev"
OWN_CALL = f"./{FOLDER}/{JOBS}"
LOCAL = re.compile(rf"^\s+uses:\s*\./({re.escape(FOLDER)}/[\w.-]+\.ya?ml)\s*$", re.MULTILINE)
ADMITTED = re.compile(rf"\$\{{\{{ needs\.{ADMISSION}\.outputs\.({'|'.join(POOLS)}) \}}\}}")
SHA = re.compile(r"[0-9a-f]{40}")
Workflow = dict[Any, Any]
ADMISSION_JOB: Workflow = {
    "runs-on": "ubuntu-latest",
    "timeout-minutes": 5,
    "outputs": {pool: f"${{{{ steps.admit.outputs.{pool} }}}}" for pool in POOLS},
    "steps": [
        {
            "name": "Read the protected admission policy",
            "uses": "actions/checkout@v4",
            "with": {
                "repository": REPOSITORY,
                "ref": "dev",
                "persist-credentials": False,
                "sparse-checkout": (
                    "/scripts/__init__.py\n"
                    "/scripts/ci_lab_admission.py\n"
                    "/scripts/ci_runner_trust.py\n"
                    "/scripts/ci_tests_file.py\n"
                    "/.github/workflows/trusted-actors.json\n"
                ),
                "sparse-checkout-cone-mode": False,
            },
        },
        {
            "name": "Decide the runners from the run's own context",
            "id": "admit",
            "env": {"JOB_WORKFLOW_REF": "${{ job.workflow_ref }}", "LOADED": "${{ job.workflow_sha }}"},
            "run": "python3 -m scripts.ci_lab_admission",
        },
    ],
}


CALLED: Workflow = {
    "needs": "choose",
    "permissions": {"actions": "write", "contents": "read"},
    "with": {"gate_plant": "${{ inputs.gate_plant || false }}", "base": "${{ inputs.base || '' }}"},
}
TRIGGER_JOBS: dict[str, Workflow] = {
    "choose": {
        "runs-on": "ubuntu-latest",
        "timeout-minutes": 5,
        "permissions": {"actions": "read", "contents": "read"},
        "outputs": {"copy": "${{ steps.choose.outputs.copy }}"},
        "steps": [
            {
                "uses": "actions/checkout@v4",
                "with": {
                    "ref": "${{ github.sha }}",
                    "persist-credentials": False,
                    "sparse-checkout": "/scripts/__init__.py\n/scripts/ci_tests_file.py\n",
                    "sparse-checkout-cone-mode": False,
                },
            },
            {
                "name": "Use dev's copy of the jobs only when the graded commit holds the same one",
                "id": "choose",
                "env": {"GH_TOKEN": "${{ github.token }}"},
                "run": (
                    'gh api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID" > "$RUNNER_TEMP/run.json"\n'
                    'python3 -m scripts.ci_tests_file --graded "$GITHUB_SHA" --run "$RUNNER_TEMP/run.json"\n'
                ),
            },
        ],
    },
    "tests": {**CALLED, "if": "needs.choose.outputs.copy == 'dev'", "uses": DEV_CALL},
    "tests-own": {**CALLED, "name": "tests", "if": "needs.choose.outputs.copy == 'own'", "uses": OWN_CALL},
    "required": {
        "name": "Gate — Required",
        "needs": ["choose", "tests", "tests-own"],
        "if": "${{ always() }}",
        "runs-on": "ubuntu-latest",
        "timeout-minutes": 5,
        "steps": [
            {
                "name": "Require the gate of the one copy this run chose",
                "env": {
                    "COPY": "${{ needs.choose.outputs.copy }}",
                    "DEV": "${{ needs.tests.result }}",
                    "DEV_GATE": "${{ needs.tests.outputs.gate }}",
                    "OWN": "${{ needs.tests-own.result }}",
                    "OWN_GATE": "${{ needs.tests-own.outputs.gate }}",
                },
                "run": (
                    'echo "copy=$COPY dev=$DEV/$DEV_GATE own=$OWN/$OWN_GATE"\n'
                    'case "$COPY" in\n'
                    '  dev) [[ "$DEV_GATE" == success && "$OWN" == skipped ]] ;;\n'
                    '  own) [[ "$OWN_GATE" == success && "$DEV" == skipped ]] ;;\n'
                    "  *) false ;;\n"
                    'esac || { echo "::error::The Tests jobs this commit must pass did not pass."; exit 1; }\n'
                ),
            }
        ],
    },
}
CALL_SECRETS: tuple[object, ...] = ()


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True, timeout=120).stdout


def called_files(commit: str) -> dict[str, str]:
    """Return the blob of the jobs file and of every file it calls in turn at the commit, '' for one it lacks."""
    listed = {
        path: entry.split()[2]
        for entry, _, path in (line.partition("\t") for line in _git("ls-tree", "-r", commit, FOLDER).splitlines())
    }
    found: dict[str, str] = {}
    pending = [f"{FOLDER}/{JOBS}"]
    while pending:
        path = pending.pop()
        if path in found:
            continue
        found[path] = listed.get(path, "")
        if found[path]:
            pending += LOCAL.findall(_git("cat-file", "blob", found[path]))
    return found


def differing(graded: str, loaded: str) -> list[str]:
    """Return the called files that are not the same at the graded commit and the commit the run loaded them from."""
    if not SHA.fullmatch(graded) or not SHA.fullmatch(loaded):
        raise ValueError("The graded and the loaded commit are full commit ids")
    if graded == loaded:
        return []
    for commit in (graded, loaded):
        _git("fetch", "--no-tags", "--depth", "1", "origin", commit)
    ours, theirs = called_files(graded), called_files(loaded)
    return sorted(path for path in ours.keys() | theirs.keys() if ours.get(path) != theirs.get(path))


def loaded_commit(run: Mapping[str, Any]) -> str:
    """Return the commit GitHub loaded dev's jobs file from for this run, or '' when its record names none."""
    rows = cast("list[dict[str, Any]]", run.get("referenced_workflows") or [])
    return next((str(row["sha"]) for row in rows if row.get("path") == DEV_CALL), "")


def choose(run: Mapping[str, Any], graded: str) -> tuple[str, list[str]]:
    loaded = loaded_commit(run)
    changed = differing(graded, loaded) if loaded else [f"{FOLDER}/{JOBS}"]
    return ("own" if changed else "dev"), changed


def jobs_of(workflow: Mapping[Any, Any]) -> dict[str, Workflow]:
    return cast("dict[str, Workflow]", workflow.get("jobs") or {})


def _needs(job: Mapping[Any, Any]) -> list[str]:
    needs = cast("str | list[str]", job.get("needs") or [])
    return [needs] if isinstance(needs, str) else needs


def _plain(job: Workflow, policy: dict[str, Any]) -> Workflow:
    from scripts.ci_runner_trust import CLASS_POOLS, selector

    plain = dict(job)
    if ADMISSION in _needs(job):
        kept = [need for need in _needs(job) if need != ADMISSION]
        plain["needs"] = kept
        if not kept:
            del plain["needs"]
    admitted = ADMITTED.fullmatch(str(job.get("runs-on")))
    if admitted:
        plain["runs-on"] = selector(
            policy, CLASS_POOLS[admitted[1]], queue=admitted[1] == "standard", trusted_reruns=True
        )
    return plain


def view(workflows: Mapping[str, Workflow], policy: dict[str, Any]) -> dict[str, Workflow]:
    """Return the workflows with the jobs file read as part of test.yml and the admission wiring read as selectors."""
    from scripts import ci_lab_jobs

    seen: dict[str, Workflow] = {}
    for file, workflow in ci_lab_jobs.inline(workflows, policy).items():
        jobs = jobs_of(workflow)
        if ADMISSION in jobs:
            plain = {name: _plain(job, policy) for name, job in jobs.items() if name != ADMISSION}
            workflow = {**workflow, "jobs": plain}
        seen[file] = workflow
    called = seen.pop(JOBS, None)
    if called is not None and calls(workflows.get(TRIGGER, {})):
        kept = {key: value for key, value in called.items() if key not in ("name", "on", True)}
        seen[TRIGGER] = {**seen[TRIGGER], **kept}
    return seen


def calls(trigger: Mapping[Any, Any]) -> bool:
    """Say whether the workflow calls the jobs file, however it spells the path."""
    return any(Path(str(job.get("uses")).partition("@")[0]).name == JOBS for job in jobs_of(trigger).values())


def problems(workflows: Mapping[str, Workflow]) -> list[str]:
    """Return what the raw files hold that `view` would hide: anything but the reviewed wiring."""
    found: list[str] = []
    for file, workflow in workflows.items():
        jobs = jobs_of(workflow)
        if ADMISSION not in jobs and file != JOBS:
            found += [
                f"{file}/{name}: the file has no admission job to take a runner from"
                for name, job in jobs.items()
                if ADMISSION in str(job.get("runs-on"))
            ]
            continue
        if jobs.get(ADMISSION) != ADMISSION_JOB:
            found.append(f"{file}/{ADMISSION}: the admission job differs from the reviewed one")
        for name, job in jobs.items():
            if job.get("secrets") == "inherit":
                found.append(f"{file}/{name}: a called file gets the secrets it names, never all of them")
            runner = job.get("runs-on")
            admitted = ADMITTED.fullmatch(str(runner)) is not None and ADMISSION in _needs(job)
            if runner not in (None, "ubuntu-latest") and not admitted:
                found.append(f"{file}/{name}: a job takes its runner from its own file's admission output alone")
    if JOBS in workflows and set(events(workflows[JOBS])) != {"workflow_call"}:
        found.append(f"{JOBS}: the jobs file runs only when it is called")
    if set(workflows.get(JOBS, {})) - {"name", "on", True, "permissions", "jobs"}:
        found.append(f"{JOBS}: the jobs file sets only its name, its call, its permissions and its jobs")
    from scripts import ci_lab_jobs

    return found + _trigger_problems(workflows) + ci_lab_jobs.problems(workflows)


def events(workflow: Mapping[Any, Any]) -> list[str]:
    declared = cast("str | list[str] | dict[str, Any]", workflow.get("on", workflow.get(True)) or [])
    return [declared] if isinstance(declared, str) else list(declared)


def _trigger_problems(workflows: Mapping[str, Workflow]) -> list[str]:
    trigger = workflows.get(TRIGGER, {})
    if not calls(trigger):
        return []
    found = [] if JOBS in workflows else [f"{TRIGGER}: the workflow calls {JOBS}, which is missing"]
    jobs = {
        name: {key: value for key, value in job.items() if key != "secrets"} for name, job in jobs_of(trigger).items()
    }
    if jobs != TRIGGER_JOBS:
        found.append(f"{TRIGGER}: the jobs beside the call and the call itself differ from the reviewed ones")
    held = [job["secrets"] for job in jobs_of(trigger).values() if "secrets" in job]
    if any(secrets not in CALL_SECRETS for secrets in held):
        found.append(f"{TRIGGER}: no reviewed form hands the called file its secrets")
    if set(trigger) & {"env", "defaults"} or trigger.get("permissions") != {"contents": "read"}:
        found.append(f"{TRIGGER}: the workflow sets only its triggers, its concurrency and read access to contents")
    return found


def load(root: Path, file: str = TRIGGER) -> Workflow:
    """Return one workflow of the tree as `view` reads it."""
    import yaml

    folder = root / FOLDER
    policy = folder / "trusted-actors.json"
    paths = [folder / file, *([folder / JOBS] if file == TRIGGER and (folder / JOBS).is_file() else [])]
    workflows: dict[str, Workflow] = {path.name: yaml.safe_load(path.read_text()) for path in paths}
    if len(paths) == 1 and ADMISSION not in jobs_of(workflows[file]):
        return workflows[file]
    return view(workflows, json.loads(policy.read_text()))[file]


def jobs_path(root: Path) -> Path:
    """Return the file of the tree that holds the Tests jobs."""
    trigger = root / FOLDER / TRIGGER
    return root / FOLDER / JOBS if DEV_CALL in trigger.read_text() else trigger


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Choose the copy of the Tests jobs that grades this commit")
    parser.add_argument("--graded", required=True)
    parser.add_argument("--run", type=Path, required=True)
    args = parser.parse_args(argv)
    copy, changed = choose(json.loads(args.run.read_text()), args.graded)
    for path in changed:
        print(f"{path} differs from the file dev holds")
    print(f"This run uses {'its own' if copy == 'own' else 'the dev'} copy of the Tests jobs")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        stream.write(f"copy={copy}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
