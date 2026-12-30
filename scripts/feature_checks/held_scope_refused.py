"""Live check that no write leaves a blank held scope piece on a task and no engineer takes a held piece out, asked of the
installed ledger over one task held in memory."""

from typing import Any
from unittest.mock import MagicMock

from scripts.feature_checks import op_context_typed

ENGINEER, MASTER, SLAVE = "engineer@a1b2c3-0001", "master@a1b2c3-0002", "slave@a1b2c3-0003"
HELD = {"by": MASTER, "text": "probe"}
ADDED = {"by": ENGINEER, "text": "more"}


def refused() -> bool:
    """Whether a cleared description and an engineer's shortened list leave the held piece alone, while a new
    description is held, beside the held list too, and the swarm, a master and a slave take the piece out."""
    kept = [_held(MASTER, {"description": " "}), _held(ENGINEER, {"pending_scope": []})]
    taken = [_held(by, {"pending_scope": []}) for by in ("swarm", MASTER, SLAVE)]
    new: dict[str, Any] = {"description": ADDED["text"]}
    added = [_held(ENGINEER, new), _held(ENGINEER, {**new, "pending_scope": [HELD]})]
    return kept == [[HELD], [HELD]] and taken == [[], [], []] and added == [[HELD, ADDED], [HELD, ADDED]]


def _held(by: str, fields: dict[str, Any]) -> list[dict[str, str]]:
    """The pieces a task with one held piece and an open pull request holds once ``by`` wrote the fields."""
    op_context_typed.importable()
    from scripts.swarm_ledger import ledger_tasks

    task: dict[str, Any] = {"id": "probe", "state": "pr", "description": "scope", "pending_scope": [HELD]}
    doc: dict[str, Any] = {"phases": [], "tasks": [task]}
    ctx = MagicMock(at=1, slug="probe", meta={"members": {}}, refused=[])
    op = {"op": "task_update", "id": by, "by": by, "item": "tasks/probe", "fields": fields}
    ledger_tasks.apply(doc, op, ctx)
    pieces: list[dict[str, str]] = task["pending_scope"]
    return pieces
