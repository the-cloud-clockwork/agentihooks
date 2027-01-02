"""Live check that a commit whose gate ended green without promoting gets a new gate, and that one whose gate promoted
or still runs gets none. The installed start is played against a made up GitHub."""

from typing import Any
from unittest.mock import Mock, patch

PROMOTED, HEAD = "a" * 40, "b" * 40


def _starts(status: str, conclusion: str | None, *release: str) -> bool:
    """Whether the installed start begins a new gate for a commit that has one gate run. The release is how the release
    run of that gate ended, and is left out when it has none. A run the start sends is listed as reserved."""
    from scripts import ci_gate_dispatch

    listed = [{"id": 1, "run_attempt": 2, "status": status, "conclusion": conclusion}]
    sent: list[str] = []

    def api(path: str) -> Any:
        if f"/{ci_gate_dispatch.RELEASE}/" in path:
            other = {"status": "completed", "conclusion": "success", "display_title": f"Release of {HEAD} from gate 11"}
            own = {"status": "completed", "display_title": f"Release of {HEAD} from gate 1"}
            return {"workflow_runs": [other, *({**own, "conclusion": ended} for ended in release)]}
        if "/test.yml/" in path:
            made = {"head_sha": HEAD, "actor": {"login": ci_gate_dispatch.STARTER}}
            return {"workflow_runs": [{**made, **run} for run in listed]}
        if "/git/trees/" in path:
            return {"tree": [{"path": ".github", "sha": "same"}]}
        return {"sha": HEAD, "commit": {"message": f"Graded dev revision: {PROMOTED}"}}

    def run(*command: str) -> str:
        sent.append(command[-1])
        if command[1] == "workflow":
            listed.append({"id": 2, "run_attempt": 1, "status": "completed", "conclusion": "skipped"})
        return ""

    with (
        patch.object(ci_gate_dispatch, "_api", api),
        patch.object(ci_gate_dispatch, "_run", run),
        patch.object(ci_gate_dispatch, "contains", Mock(return_value=True)),
    ):
        ci_gate_dispatch.start("o/r", HEAD)
    return any(command.endswith("/runs/2/rerun") for command in sent)


def started_again() -> bool:
    """Whether only the green gate that did not promote is started again."""
    unpromoted = _starts("completed", "success")
    promoted = _starts("completed", "success", "success")
    running = _starts("in_progress", None)
    return unpromoted and not promoted and not running
