"""Live check that a type proof started on dev grades the whole tree instead of refusing the landed commit, that a
branch whose head is already on dev stays refused, and that a run of dev proves no branch."""

import os
import subprocess
from typing import Any

import yaml

from scripts.feature_checks import shipped_file

WORKFLOW = ".github/workflows/proofs.yml"
DEV = "github.ref == 'refs/heads/dev'"
LANDED_HEAD = "git() { return 0; }\n"


def _proves_no_branch() -> bool:
    from scripts.ci_prepush import type_proof

    push = type_proof.Push(("owner", "repo"), "head", "tree", "branch", False)
    green = {"nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}

    def run(branch: str) -> dict[str, Any]:
        suite = {"branch": {"name": branch}, "commit": {"tree": {"oid": "tree"}}, "checkRuns": green}
        return {"url": branch, "checkSuite": suite}

    alone = type_proof.newest([run("dev")], push)
    beside = type_proof.newest([run("dev"), run("branch")], push)
    return alone == ("no", "") and beside == (type_proof.GREEN, "branch")


def _takes_landed_head(step: dict[str, Any], on_dev: str) -> bool:
    values = {"PATH": os.environ.get("PATH", os.defpath), "ON_DEV": on_dev}
    command = ["bash", "-e", "-c", LANDED_HEAD + step["run"]]
    return subprocess.run(command, env=values, capture_output=True, timeout=30).returncode == 0


def graded() -> bool:
    """Whether the type job takes a landed head on dev alone, grades the whole tree there, and reads the dropped check
    steps only once it holds the base tree."""
    steps = yaml.safe_load(shipped_file.kept(WORKFLOW))["jobs"]["branch-type-gate"]["steps"]
    refusal = next(step for step in steps if "merge-base --is-ancestor" in step.get("run", ""))
    tree = [step for step in steps if step.get("run") == "python -m scripts.type_gate --tree"]
    base = next(step for step in steps if "git worktree add" in step.get("run", ""))
    kept = next(step for step in steps if "scripts.kept_steps" in step.get("run", ""))
    return (
        _proves_no_branch()
        and refusal.get("env", {}).get("ON_DEV") == f"${{{{ {DEV} }}}}"
        and _takes_landed_head(refusal, "true")
        and not _takes_landed_head(refusal, "false")
        and [step.get("if") for step in tree] == [DEV]
        and bool(base.get("id"))
        and f"steps.{base['id']}.outcome == 'success'" in kept["if"]
    )
