"""Live check that the installed queue command lets an unchanged head queue again when its stale merge group holds a
cancelled job no runner took, and still refuses one whose job had a runner. It asks GitHub nothing."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

AT = "2026-12-07T19:26:32Z"
STALE = "##[error]queue group is no longer current\n##[error]The operation was canceled."


def _queues(runner_id: int) -> bool:
    """Whether the head queues when the job without a log carries that runner id and no steps."""
    from scripts.swarm import github_reads, merge_queue, queue_exit
    from scripts.swarm.store import SwarmError

    ended: dict[str, Any] = {"conclusion": "cancelled", "started_at": AT, "completed_at": AT}
    jobs: list[dict[str, Any]] = [
        {**ended, "id": 1, "name": queue_exit.GATE, "runner_id": 3, "steps": [{"name": "Verify"}]},
        {**ended, "id": 2, "name": "Promotion ready", "runner_id": runner_id, "steps": []},
    ]
    group = {
        "id": 5,
        "name": "Tests",
        "conclusion": "cancelled",
        "head_branch": f"gh-readonly-queue/dev/pr-7-{'b' * 40}",
        "head_sha": "group",
        "created_at": AT,
        "html_url": "https://github.com/o/r/actions/runs/5",
    }

    def rest(path: str, run: object) -> dict[str, Any]:
        if "/jobs?" in path:
            return {"total_count": len(jobs), "jobs": jobs}
        if "/commits/" in path:
            return {"commit": {"committer": {"date": AT}}}
        return {"total_count": 1, "workflow_runs": [group]}

    def log(caller: str, args: list[str], **options: object) -> SimpleNamespace:
        kept = "/jobs/1/" in args[1]
        return SimpleNamespace(returncode=0 if kept else 1, stdout=STALE if kept else "")

    removal: dict[str, Any] = {"resource": {"timelineItems": {"nodes": []}}}
    with (
        patch.object(merge_queue, "rest", side_effect=rest),
        patch.object(merge_queue, "graphql", return_value=removal),
        patch.object(github_reads, "rest", side_effect=log),
    ):
        try:
            queue_exit.require_fresh("https://github.com/o/r/pull/7", "head")
        except SwarmError:
            return False
    return True


def requeues() -> bool:
    return _queues(0) and not _queues(4)
