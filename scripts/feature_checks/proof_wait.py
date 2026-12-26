"""Live check that a swarm wait on a type proof ends with its type gate, red on a new finding and not on a broken job."""

from typing import Any
from unittest.mock import patch

from scripts.swarm import run_wait

TARGET = "https://github.com/probe/probe/actions/runs/1"
FINDING = "a.py:1: rule: text"


def _outcome(conclusion: str | None, failed_step: str = "") -> str:
    """What the wait on a proof run still going answers while its type gate has this ``conclusion``, None while it runs,
    and its rule scan failed in ``failed_step`` or, without one, passed."""
    run: dict[str, Any] = {"status": "in_progress", "conclusion": None, "path": ".github/workflows/proofs.yml"}
    gate = {"name": "branch-type-gate", "status": "completed" if conclusion else "in_progress"}
    scan = {
        "name": "branch-own-rules",
        "id": 1,
        "status": "completed",
        "conclusion": "failure" if failed_step else "success",
        "steps": [{"name": failed_step, "conclusion": "failure"}],
    }
    jobs = {"jobs": [scan, {**gate, "conclusion": conclusion}]}
    notes = [{"path": "a.py", "annotation_level": "failure", "title": "rule", "message": FINDING}]

    def read(endpoint: str, caller: str) -> Any:
        if "/annotations" in endpoint:
            return notes
        return jobs if "/jobs" in endpoint else run

    with patch.object(run_wait, "read", read), patch.object(run_wait, "_api", read):
        return run_wait.run_resolution(TARGET)


def reads_type_gate() -> bool:
    """Whether the wait holds while the type gate runs, ends green once it passed beside a scan a lost runner broke, and
    ends red with the finding once the scan holds one."""
    found = _outcome("success", run_wait.HOLD_STEP)
    broken = _outcome("success", "Set up job")
    return not _outcome(None) and broken.endswith("now green") and "now red" in found and found.endswith(FINDING)
