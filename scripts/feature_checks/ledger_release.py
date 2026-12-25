"""Live check that the gate compares the released ledger with the graded head and that promotion waits for it."""

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
JOB = "ledger-equivalence"
CALLED = "release-equivalence.yml"
REPLAYS = {f'bash "$GRADER/tests/swarm_ledger/equivalence.sh" {part}' for part in ("plant", "store", "page")}


def _waits(job: dict[str, Any]) -> bool:
    return JOB in job["needs"] and f"&& needs.{JOB}.result == 'success' &&" in job["if"]


def held() -> bool:
    """Whether a difference between the released ledger and the graded head keeps the release back."""
    gate, called = (yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8")) for name in ("test.yml", CALLED))
    jobs = gate["jobs"]
    job = jobs.get(JOB, {})
    steps: list[dict[str, Any]] = called["jobs"]["compare"]["steps"]
    return (
        job.get("uses") == f"./.github/workflows/{CALLED}"
        and job["with"] == {"base": "${{ inputs.base }}"}
        and {step["run"] for step in steps if "equivalence.sh" in step.get("run", "")} == REPLAYS
        and not any(step.get("continue-on-error") for step in steps)
        and all(_waits(jobs[name]) for name in ("promotion-ready", "promote"))
    )
