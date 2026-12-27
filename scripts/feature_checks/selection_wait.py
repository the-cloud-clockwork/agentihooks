"""Live check that a swarm wait on a branch check ends red with its test selection, and that a wait on dev holds."""

from typing import Any
from unittest.mock import patch

from scripts.swarm import run_wait

TARGET = "https://github.com/probe/probe/actions/runs/1"
REASON = "No measured base, so no test shard starts."


def _outcome(conclusion: str | None, branch: str = "probe") -> str:
    """What the wait on a Tests run of ``branch`` still going answers while its test selection has this ``conclusion``,
    None while it runs."""
    run: dict[str, Any] = {
        "status": "in_progress",
        "conclusion": None,
        "path": ".github/workflows/test.yml",
        "event": "workflow_dispatch",
        "head_branch": branch,
    }
    status = "completed" if conclusion else "in_progress"
    jobs = {"jobs": [{"name": "select", "id": 1, "status": status, "conclusion": conclusion}]}
    notes = [{"annotation_level": "failure", "title": "", "message": REASON}]

    def read(endpoint: str, caller: str) -> Any:
        if "/annotations" in endpoint:
            return notes
        return jobs if "/jobs" in endpoint else run

    with patch.object(run_wait, "read", read), patch.object(run_wait, "_api", read):
        return run_wait.run_resolution(TARGET)


def ends_with_selection() -> bool:
    """Whether the wait ends red with the reason once the selection of a branch failed, and holds while the selection
    runs, once it passed and on a run of dev."""
    red = _outcome("failure")
    held = [_outcome(None), _outcome("success"), _outcome("failure", "dev")]
    return "now red" in red and red.endswith(REASON) and not any(held)
