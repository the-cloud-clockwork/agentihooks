"""Live check that a swarm wait on a type proof ends with its type gate job, not with the jobs that only inform."""

from typing import Any
from unittest.mock import patch

from scripts.swarm import run_wait

TARGET = "https://github.com/probe/probe/actions/runs/1"


def _outcome(status: str, conclusion: str | None) -> str:
    """What the wait on a proof run still going answers while its type gate job stands at ``status``."""
    run: dict[str, Any] = {"status": "in_progress", "conclusion": None, "path": ".github/workflows/proofs.yml"}
    gate = {"name": "branch-type-gate", "status": status, "conclusion": conclusion}
    jobs = {"jobs": [{"name": "branch-own-rules", "status": "queued", "conclusion": None}, gate]}

    def read(endpoint: str, caller: str) -> dict[str, Any]:
        return jobs if "/jobs" in endpoint else run

    with patch.object(run_wait, "read", read):
        return run_wait.run_resolution(TARGET)


def reads_type_gate() -> bool:
    """Whether the wait holds while the type gate runs and ends green once it passed, with another job still queued."""
    return not _outcome("in_progress", None) and _outcome("completed", "success").endswith("now green")
