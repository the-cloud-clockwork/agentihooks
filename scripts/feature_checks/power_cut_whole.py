"""Live check that no release goes out without the power cut played whole, with the swarm's own starters behind the
keeper, read from the workflows and the actions of the two power cut jobs."""

import sys
from pathlib import Path

from scripts.feature_checks import power_cut_gate

JOB = "power-cut-whole"
PLAYED = 'python -m tests.chaos.gate --plays 5 --report "$PROOF_REPORT_DIR/power-cut-whole.json" --whole'


def held(github: Path = power_cut_gate.GITHUB) -> bool:
    """Whether both power cut jobs stand before main: the plays with the keeper alone and, in a job of their own,
    the whole plays."""
    return power_cut_gate.held(github) and power_cut_gate.job_held(github, JOB, PLAYED)


if __name__ == "__main__":
    sys.exit(0 if held() else 1)
