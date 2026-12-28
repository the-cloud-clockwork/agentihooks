"""Live check that no release goes out without the power cut gate green, read from the workflows and the gate's action."""

import sys
from pathlib import Path
from typing import Any

import yaml

GITHUB = Path(__file__).resolve().parents[2] / ".github"
JOB, KEY = "power-cut", "./.github/actions/input-key"
PLAYED = 'python -m tests.chaos.gate --plays 5 --report "$PROOF_REPORT_DIR/power-cut.json"'
ON_DEV = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"
ON_A_MISS = "steps.key.outputs.hit != 'true'"
CONSUMERS = ("promotion-ready", "promote")
SOFTENED = {"if", "continue-on-error"}


def _read(path: Path) -> dict[Any, Any]:
    found: dict[Any, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return found


def job_held(github: Path, job: str, played: str) -> bool:
    """Whether a job of the full check on dev runs the action of its own name on a miss of its own input key, that
    action runs the given plays with nothing that lets a failed play pass, and both promotion jobs need the job and
    require its success."""
    jobs = _read(github / "workflows" / "test.yml")["jobs"]
    cut = jobs.get(job, {})
    steps = cut.get("steps", [])
    action = f"./.github/actions/{job}"
    path = github / "actions" / job / "action.yml"
    runs = [step for step in _read(path)["runs"]["steps"] if step.get("run") == played] if path.is_file() else []
    return (
        ON_DEV in str(cut.get("if", ""))
        and "continue-on-error" not in cut
        and [step for step in steps if step.get("uses") == action] == [{"uses": action, "if": ON_A_MISS}]
        and [step.get("with") for step in steps if step.get("uses") == KEY] == [{"job": job}]
        and len(runs) == 1
        and not SOFTENED & set(runs[0])
        and all(
            job in jobs[consumer]["needs"] and f"needs.{job}.result == 'success'" in jobs[consumer]["if"]
            for consumer in CONSUMERS
        )
    )


def held(github: Path = GITHUB) -> bool:
    """Whether no release goes out without the five plays of the power cut with the keeper alone."""
    return job_held(github, JOB, PLAYED)


if __name__ == "__main__":
    sys.exit(0 if held() else 1)
