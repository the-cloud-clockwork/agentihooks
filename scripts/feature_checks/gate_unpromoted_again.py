"""Live check that a commit whose gate ended green without promoting gets a new gate, and that one whose gate promoted
or still runs gets none. The installed start is played against a made up GitHub."""

from typing import Any
from unittest.mock import Mock, patch

PROMOTED, HEAD = "a" * 40, "b" * 40


def _starts(status: str, conclusion: str | None, *promotion: str) -> bool:
    """Whether the installed start begins a gate for a commit beside its gate run and the ends of its promotion job."""
    from scripts import ci_gate_dispatch

    def api(path: str) -> Any:
        if "/check-suites/7/" in path:
            return {"check_runs": [{"conclusion": ended} for ended in promotion]}
        if "/test.yml/" in path:
            held = {"status": status, "conclusion": conclusion, "head_sha": HEAD, "check_suite_id": 7}
            return {"workflow_runs": [held]}
        return {"sha": HEAD, "commit": {"message": f"Graded dev revision: {PROMOTED}"}}

    run = Mock(return_value="")
    with (
        patch.object(ci_gate_dispatch, "_api", api),
        patch.object(ci_gate_dispatch, "_run", run),
        patch.object(ci_gate_dispatch, "contains", Mock(return_value=True)),
    ):
        ci_gate_dispatch.start("o/r", HEAD)
    return run.called


def started_again() -> bool:
    """Whether only the green gate that did not promote is started again."""
    held = _starts("completed", "success", "success") or _starts("in_progress", None)
    return _starts("completed", "success") and not held
