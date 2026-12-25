"""Live check that a merge waits for the gate a repository declares itself when its rules name no required check, asked
of the installed merge step over one pull request held in memory."""

from typing import Any
from unittest.mock import Mock, patch

URL = "https://github.com/o/r/pull/7"
HEAD = "probe"


def _answer(job: str, conclusion: str | None) -> dict[str, Any]:
    """GitHub's answer for a pull request whose workflow declares ``job`` and reports it with ``conclusion``."""
    tree = {"entries": [{"name": "ci.yml", "object": {"text": f"jobs:\n  gate:\n    name: {job}\n"}}]}
    workflow = {"id": "W", "name": "CI", "resourcePath": "/o/r/actions/workflows/ci.yml"}
    suite = {"workflowRun": {"databaseId": 1, "event": "pull_request", "workflow": workflow}}
    check = {"databaseId": 1, "name": job, "conclusion": conclusion, "isRequired": False, "checkSuite": suite}
    commit: dict[str, Any] = {
        "id": "commit",
        "oid": HEAD,
        "committedDate": "2026-12-25T01:00:00Z",
        "file": {"object": tree},
        "statusCheckRollup": {"contexts": {"nodes": [check], "pageInfo": {"hasNextPage": False}}},
        "checkSuites": {"nodes": [], "pageInfo": {"hasNextPage": False}},
    }
    return {"data": {"resource": {"state": "OPEN", "headRefOid": HEAD, "commits": {"nodes": [{"commit": commit}]}}}}


def held() -> bool:
    """Whether a running and a red declared gate hold the merge, while a green one and a repository that declares no
    gate do not."""
    from scripts.swarm import ledger_events, merge_queue
    from scripts.swarm.store import SwarmError

    def holds(job: str, conclusion: str | None) -> bool:
        port = Mock()
        port.graph.return_value = _answer(job, conclusion)
        with (
            patch.object(merge_queue, "required_names", return_value={}),
            patch.object(merge_queue, "_port", return_value=port),
            patch.object(ledger_events.run_wait, "backing_off", return_value=False),
        ):
            try:
                merge_queue.require_green(URL, HEAD, Mock())
            except SwarmError as exc:
                return merge_queue.OWN_GATE in str(exc)
        return False

    gate = ledger_events.GATE
    return holds(gate, None) and holds(gate, "FAILURE") and not holds(gate, "SUCCESS") and not holds("Summary", None)
