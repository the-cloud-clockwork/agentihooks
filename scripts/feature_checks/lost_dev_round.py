"""Live check that the lost runner watchdog watches dev rounds: one held only by a lost runner is cancelled and started
again, and one that a newer dev round replaces is only cancelled."""

import json
from typing import Any
from unittest.mock import patch

ROUND: dict[str, Any] = {
    "id": 7,
    "run_attempt": 1,
    "run_number": 70,
    "workflow_id": 6,
    "status": "in_progress",
    "conclusion": None,
    "event": "push",
    "head_branch": "dev",
    "path": ".github/workflows/dev-push.yml",
}
LOST: dict[str, Any] = {
    "name": "short / tests leg 4",
    "status": "in_progress",
    "conclusion": None,
    "runner_name": "gone",
    "started_at": "2026-12-27T00:00:00Z",
}


def _asked(newer: list[dict[str, Any]]) -> list[str]:
    """What the watchdog asks GitHub to do with the lost round while the newer rounds exist."""
    from datetime import timedelta

    from scripts import ci_lost_runner

    posts: list[str] = []

    def api(*args: str) -> str:
        if args[0] == "-X":
            posts.append(args[2].rpartition("/")[2])
            return ""
        if any("/jobs?" in arg for arg in args):
            return json.dumps(LOST)
        if any("/runs?" in arg for arg in args):
            return json.dumps({"workflow_runs": [*newer, ROUND]})
        return json.dumps({**ROUND, "status": "completed"} if posts else ROUND)

    def nobody(_org: str) -> set[str]:
        return set()

    with patch.object(ci_lost_runner, "_api", api), patch.object(ci_lost_runner.time, "sleep"):
        ci_lost_runner.watch("o/r", ROUND, {"jobs": {"short": {}}}, timedelta(0), nobody)
    return posts


def ends_soon() -> bool:
    from scripts import ci_lost_runner

    return (
        "dev-push.yml" in ci_lost_runner.WATCHED
        and _asked([]) == ["cancel", "rerun-failed-jobs"]
        and _asked([{"run_number": 71, "conclusion": None}]) == ["cancel"]
    )
