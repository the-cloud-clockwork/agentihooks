"""Live check that no writer sends the marks of a relay with a comment, asked of the installed ledger over one task held
in memory."""

from typing import Any
from unittest.mock import patch

from scripts.feature_checks import op_context_typed

MASTER = "master@a1b2c3-0002"
WORDS = "In scope: probe the retry"
COMMENT = {"op": "add", "id": "c1", "thread": "tasks/probe/comments", "text": WORDS}
RELAY = {"op": "relay", "id": "r1", "by": MASTER, "item": "tasks/probe", "text": WORDS, "quote": WORDS}
MARKS = {"relayed_by": MASTER, "relayed_from": "master pane", "quote": WORDS}


def refused() -> bool:
    """Whether a comment sent with any mark stores nothing, while a master's relay of verified words keeps its marks
    and a comment typed by the operator is stored as his."""
    marked = [_stored({**COMMENT, mark: value}) for mark, value in MARKS.items()]
    his = {"by": "operator", "text": WORDS}
    return [*marked, _stored(COMMENT), _stored(RELAY)] == [[], [], [], [his], [{**his, **MARKS}]]


def _stored(op: dict[str, Any]) -> list[dict[str, Any]]:
    """The comments held for a task with an open pull request once the ledger was sent ``op``."""
    op_context_typed.importable()
    from scripts.swarm_ledger import ledger_core

    task: dict[str, Any] = {"id": "probe", "state": "pr", "comments": []}
    meta = {"rev": 0, "stamps": {}, "events": [], "members": {MASTER: {"role": "orchestrator"}}}
    try:
        ledger_core.check_body({"ops": [op]})
    except ValueError:
        return []
    with patch.object(ledger_core.ledger_relay, "verified", return_value=WORDS):
        ledger_core.apply_op({"phases": [], "tasks": [task]}, op, ledger_core.Context(meta, 1))
    return [*task["comments"], *task.get("pending_comments", {}).values()]
