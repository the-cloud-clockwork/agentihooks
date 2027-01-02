"""Live check that the combined landing proof can end green on dev, where its type gate refuses by design, so a task that
changed it closes, while a branch still needs its own type proof and a dev run proves no branch."""

import os
import subprocess
from typing import Any

import yaml

from scripts.feature_checks import shipped_file

WORKFLOW = ".github/workflows/proofs.yml"


def _proves_no_branch() -> bool:
    from scripts.ci_prepush import type_proof

    push = type_proof.Push(("owner", "repo"), "head", "tree", "branch", True)
    green = {"nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}

    def run(branch: str) -> dict[str, Any]:
        suite = {"branch": {"name": branch}, "commit": {"tree": {"oid": "tree"}}, "landingChecks": green}
        return {"url": branch, "checkSuite": suite}

    alone = type_proof.newest([run("dev")], push, "landing")
    beside = type_proof.newest([run("dev"), run("branch")], push, "landing")
    return alone == ("no", "") and beside == (type_proof.GREEN, "branch")


def _ends_green(step: dict[str, Any], **results: str) -> bool:
    passed = {name: "true" if name.endswith("ADMITTED") else "success" for name in step["env"]}
    values = {"PATH": os.environ.get("PATH", os.defpath), **passed, **results}
    return (
        subprocess.run(["bash", "-e", "-c", step["run"]], env=values, capture_output=True, timeout=30).returncode == 0
    )


def closes() -> bool:
    """Whether the verdict needs the type gate on a branch alone, and every other half on dev too."""
    step = yaml.safe_load(shipped_file.kept(WORKFLOW))["jobs"]["landing"]["steps"][0]
    return (
        _proves_no_branch()
        and step["env"].get("ON_DEV") == "${{ github.ref == 'refs/heads/dev' }}"
        and _ends_green(step, ON_DEV="true", TYPE="failure")
        and not _ends_green(step, ON_DEV="false", TYPE="failure")
        and not _ends_green(step, ON_DEV="true", TYPE="failure", SESSION_TESTS="failure")
    )
