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


def _jobs(workflow: Mapping[Any, Any]) -> dict[str, Workflow]:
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
    seen: dict[str, Workflow] = {}
    for file, workflow in workflows.items():
        jobs = _jobs(workflow)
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
    """Say whether the workflow calls the jobs file."""
    return any(job.get("uses") in (DEV_CALL, OWN_CALL) for job in _jobs(trigger).values())


def problems(workflows: Mapping[str, Workflow]) -> list[str]:
    """Return what the raw files hold that `view` would hide: an admission or a runner wired otherwise."""
    found: list[str] = []
    for file, workflow in workflows.items():
        jobs = _jobs(workflow)
        if ADMISSION in jobs and jobs[ADMISSION] != ADMISSION_JOB:
            found.append(f"{file}/{ADMISSION}: the admission job differs from the reviewed one")
        for name, job in jobs.items():
            if ADMISSION in jobs and job.get("secrets") == "inherit":
                found.append(f"{file}/{name}: a called file gets the secrets it names, never all of them")
            runner = str(job.get("runs-on"))
            if ADMISSION in runner and (ADMITTED.fullmatch(runner) is None or ADMISSION not in _needs(job)):
                found.append(f"{file}/{name}: a job takes its runner from its own file's admission output alone")
    if calls(workflows.get(TRIGGER, {})) and JOBS not in workflows:
        found.append(f"{TRIGGER}: the workflow calls {JOBS}, which is missing")
    return found


def load(root: Path, file: str = TRIGGER) -> Workflow:
    """Return one workflow of the tree as `view` reads it."""
    import yaml

    folder = root / FOLDER
    policy = folder / "trusted-actors.json"
    if not policy.is_file():
        return yaml.safe_load((folder / file).read_text())
    workflows: dict[str, Workflow] = {
        path.name: yaml.safe_load(path.read_text()) or {} for path in sorted(folder.glob("*.y*ml"))
    }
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
