"""Find a push to dev whose change no full Tests run graded, because a suite that is red on dev holds the release. Log
only by default. A repair of a red dev names the failed run in its commit message and needs no grade."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from hooks.common import log  # pyright: ignore[reportUnknownVariableType]

BRANCH = "dev"
WORKFLOW = "test.yml"
GRADES = {"coverage-ratchet": "coverage-ratchet", "type-gate-tree": "type-gate-tree (3.12)"}
SWITCH = "AGENTIHOOKS_PUSH_FULL_TESTS"
REPAIR = "Repairs dev run"
TIMEOUT_S = 20


def _run(command: list[str], root: Path, given: str | None = None) -> str:
    return subprocess.run(
        command, cwd=root, input=given, capture_output=True, text=True, check=True, timeout=TIMEOUT_S
    ).stdout


def _git(root: Path, *args: str) -> str:
    return _run(["git", *args], root).strip()


def _gh(root: Path, *args: str) -> Any:
    return json.loads(_run(["gh", "run", *args], root))


def _runs(root: Path, event: str, *args: str) -> list[dict[str, Any]]:
    fields = "databaseId,headSha,status,conclusion"
    return _gh(root, "list", "--workflow", WORKFLOW, "--event", event, "--limit", "40", "--json", fields, *args)


def _graded_repository(root: Path) -> bool:
    workflow = root / ".github" / "workflows" / WORKFLOW
    text = workflow.read_text() if workflow.is_file() else ""
    return all(f"\n  {job}:\n" in text for job in GRADES) and "gate_plant:" in text


def _known(root: Path, commit: str) -> bool:
    found = subprocess.run(["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=root, capture_output=True)
    return found.returncode == 0


def _patch(root: Path, base: str, head: str) -> str:
    return _run(["git", "patch-id", "--stable"], root, _run(["git", "diff", base, head], root)).split(" ")[0]


def _files(root: Path, base: str, head: str) -> set[str]:
    return set(_git(root, "diff", "--name-only", "--no-renames", base, head).splitlines())


def _same_change(root: Path, target: str, graded: str, head: str) -> bool:
    """Whether the graded commit carries the pushed change: the same tree, or the same patch before a rebase over dev
    commits that touched none of its files."""
    if not _known(root, graded):
        return False
    if _git(root, "rev-parse", f"{graded}^{{tree}}") == _git(root, "rev-parse", f"{head}^{{tree}}"):
        return True
    old, new = (_git(root, "merge-base", target, commit) for commit in (graded, head))
    if _patch(root, old, graded) != _patch(root, new, head):
        return False
    return not _files(root, old, new) & _files(root, new, head)


def _repair(root: Path, base: str, head: str) -> bool:
    """Whether a pushed commit names a dev run that failed since dev was last green."""
    named = [
        line.removeprefix(REPAIR).strip()
        for line in _git(root, "log", "--format=%B", f"{base}..{head}").splitlines()
        if line.startswith(REPAIR)
    ]
    if not named:
        return False
    for run in _runs(root, "push", "--branch", BRANCH):
        if run["conclusion"] == "success":
            return False
        if run["conclusion"] == "failure" and str(run["databaseId"]) in named:
            return True
    return False


def _grades(root: Path, run: int) -> dict[str, str]:
    jobs = _gh(root, "view", str(run), "--json", "jobs")["jobs"]
    found = {job["name"]: job["conclusion"] or job["status"] for job in jobs}
    return {name: found.get(name, "missing") for name in GRADES.values()}


def refusal(root: Path, remote: str, source: str) -> str | None:
    """Why this push to dev may not go yet, or None when its change is graded, is a named repair or needs no grade."""
    if not _graded_repository(root):
        return None
    target, head = f"{remote}/{BRANCH}", _git(root, "rev-parse", source)
    base = _git(root, "merge-base", target, head)
    if not _files(root, base, head) or _repair(root, base, head):
        return None
    red: list[str] = []
    for run in _runs(root, "workflow_dispatch"):
        if not _same_change(root, target, run["headSha"], head):
            continue
        grades = _grades(root, run["databaseId"])
        if set(grades.values()) == {"success"}:
            return None
        red.append(f"run {run['databaseId']} reads " + ", ".join(f"{name} {state}" for name, state in grades.items()))
    seen = red[0] if red else "no full Tests run on this change was found"
    return (
        f"BLOCKED: this push to {BRANCH} has no green full Tests run: {seen}. A suite that is red on {BRANCH} holds the "
        f"release. Push the branch and run gh workflow run {WORKFLOW} --ref <branch> -f gate_plant=true "
        f"-f base=origin/{BRANCH}, then push to {BRANCH} once {' and '.join(GRADES.values())} are green; a rebase over "
        f"commits that touch none of your files keeps the grade. To repair a red {BRANCH}, push at once with the line "
        f"'{REPAIR} <run id>' in the commit message."
    )


def held(root: Path, remote: str, source: str) -> str | None:
    """The refusal in enforce mode. Every other mode lets the push go: log only, the default, writes down which push it
    would have stopped and why, and off checks nothing."""
    mode = os.getenv(SWITCH, "observe").lower()
    found = None if mode == "off" else refusal(root, remote, source)
    if found is None or mode == "enforce":
        return found
    log(
        "push_grade log only: this push would have been stopped",
        {
            "head": _git(root, "rev-parse", source),
            "subject": _git(root, "log", "-1", "--format=%s", source),
            "to": f"{remote}/{BRANCH}",
            "worktree": str(root),
            "reason": found,
        },
    )
    return None
