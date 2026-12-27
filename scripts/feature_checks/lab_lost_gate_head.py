"""Live check that the CI lab of the installed build takes in the head of a gate run whose event it never received."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

from scripts.ci_lab import open_pulls, reconciliation

REPO, BASE = "https://github.com/probe/lab", "b" * 40


def _listed(head: str, minutes: int, now_ms: int) -> dict[str, Any]:
    """A gate run on the head that started the minutes ago, as GitHub lists it."""
    return {
        "path": open_pulls.GATE_FILE,
        "repository": {"html_url": REPO},
        "head_sha": head,
        "display_title": f"Tests since {BASE}",
        "triggering_actor": {"login": "starter"},
        "run_started_at": datetime.fromtimestamp(now_ms / 1000 - 60 * minutes, UTC).isoformat(),
    }


def found() -> bool:
    """Whether the lab takes in a lost gate head it graded as a push to dev, against the base its run names, and leaves
    alone one it was told of and one whose run is a minute old."""
    now_ms = 2 * reconciliation.FRESH_MS
    runs = [_listed("lost", 10, now_ms), _listed("told", 10, now_ms), _listed("young", 1, now_ms)]
    github = Mock()
    github.json.return_value = {"workflow_runs": runs}
    gates = open_pulls.OpenPulls(actions=lambda repo: github).gates
    reader = Mock(return_value=[], plants=Mock(return_value={}), gates=gates)

    def known(repo: str, name: str) -> bool:
        return name in ("lost", "gate/told")

    taken, lines = reconciliation.Reconciliation().run(reader, now_ms, frozenset({"probe/lab"}), known)
    heads = [(event.event, event.repo, event.head, event.base, event.actor) for event in taken]
    return not lines and heads == [("gate", REPO, "lost", BASE, "starter")]
