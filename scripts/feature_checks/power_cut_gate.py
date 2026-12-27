"""Live check that no release goes out without the power cut gate green, read from the workflows and the gate's action."""

import sys
from pathlib import Path
from typing import Any

import yaml

GITHUB = Path(__file__).resolve().parents[2] / ".github"
JOB, ACTION = "power-cut", "./.github/actions/power-cut"
PLAYED = 'python -m tests.chaos.gate --plays 5 --report "$PROOF_REPORT_DIR/power-cut.json"'
ON_DEV = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"
ON_A_MISS = "steps.key.outputs.hit != 'true'"
CONSUMERS = ("promotion-ready", "promote")
SOFTENED = {"if", "continue-on-error"}


def _read(path: Path) -> dict[Any, Any]:
    found: dict[Any, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return found


def held(github: Path = GITHUB) -> bool:
    """Whether the full check on dev plays the power cut five times through its gate module, with nothing that lets a
    failed play pass, and both promotion jobs need the job and require its success."""
    jobs = _read(github / "workflows" / "test.yml")["jobs"]
    steps = _read(github / "actions" / JOB / "action.yml")["runs"]["steps"]
    cut = jobs.get(JOB, {})
    plays = [step.get("if") for step in cut.get("steps", []) if step.get("uses") == ACTION]
    runs = [step for step in steps if step.get("run") == PLAYED]
    return (
        ON_DEV in str(cut.get("if", ""))
        and "continue-on-error" not in cut
        and plays == [ON_A_MISS]
        and len(runs) == 1
        and not SOFTENED & set(runs[0])
        and all(
            JOB in jobs[consumer]["needs"] and f"needs.{JOB}.result == 'success'" in jobs[consumer]["if"]
            for consumer in CONSUMERS
        )
    )


if __name__ == "__main__":
    sys.exit(0 if held() else 1)
