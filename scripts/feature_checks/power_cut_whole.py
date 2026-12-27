"""Live check that no release goes out without the power cut played whole, with the swarm's own starters behind the
keeper, read from the workflows and the two actions of the power cut job."""

import sys
from pathlib import Path
from typing import Any

import yaml

from scripts.feature_checks import power_cut_gate

GITHUB = power_cut_gate.GITHUB
ACTION = "./.github/actions/power-cut-whole"
PLAYED = 'python -m tests.chaos.gate --plays 5 --report "$PROOF_REPORT_DIR/power-cut-whole.json" --whole'


def _read(path: Path) -> dict[Any, Any]:
    found: dict[Any, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return found


def held(github: Path = GITHUB) -> bool:
    """Whether the job that plays the power cut before main plays it whole too: five times through the gate module,
    right after the plays of the keeper alone, on a miss of the input key only, with nothing that lets a failed play
    pass, in the job both promotion jobs require."""
    if not power_cut_gate.held(github):
        return False
    steps = _read(github / "workflows" / "test.yml")["jobs"][power_cut_gate.JOB]["steps"]
    used = [step.get("uses") for step in steps]
    after = used.index(power_cut_gate.ACTION) + 1
    action = github / "actions" / "power-cut-whole" / "action.yml"
    runs = [step for step in _read(action)["runs"]["steps"] if step.get("run") == PLAYED] if action.is_file() else []
    return (
        used.count(ACTION) == 1
        and used[after : after + 1] == [ACTION]
        and steps[after].get("if") == power_cut_gate.ON_A_MISS
        and "continue-on-error" not in steps[after]
        and len(runs) == 1
        and not power_cut_gate.SOFTENED & set(runs[0])
    )


if __name__ == "__main__":
    sys.exit(0 if held() else 1)
