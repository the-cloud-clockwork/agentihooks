"""The closing write of a task, settled when its answer is lost. The close keeps one operation until the ledger answers
it, so asking again reads the outcome the ledger saved and never applies the close twice."""

import json
import uuid
from pathlib import Path
from typing import Any

from scripts.swarm import ledger_client
from scripts.swarm.ledger_client import LedgerClient, LedgerUnreachable
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger_workspace

FILE = "unanswered-close.json"
ASKS = 2
AGAIN = (
    "the close may be saved already: run the same command again, it reads the saved outcome and closes nothing twice"
)


def close(ledger: LedgerClient, slug: str, task_id: str, fields: dict[str, Any], by: str) -> dict[str, Any]:
    """The task as the close with ``fields`` leaves it, or the ledger's refusal. A lost answer is asked for once more
    here and again by the next run of the same close, whose operation the task's work folder keeps until then."""
    path = ledger_workspace.folder(slug, task_id) / FILE
    asked = {"by": by, "fields": fields}
    operation = _kept(path, asked) or f"task_update-{uuid.uuid4().hex}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**asked, "operation": operation}), encoding="utf-8")
    try:
        closed = _answer(ledger, slug, task_id, asked, operation)
    except LedgerUnreachable:
        raise
    except SwarmError:
        path.unlink(missing_ok=True)
        raise
    path.unlink(missing_ok=True)
    return closed


def _answer(ledger: LedgerClient, slug: str, task_id: str, asked: dict[str, Any], operation: str) -> dict[str, Any]:
    lost = LedgerUnreachable()
    for _ in range(ASKS):
        try:
            with ledger_client.sent_as(operation):
                closed: dict[str, Any] = ledger.update_task(slug, task_id, asked["fields"], by=asked["by"])  # pyright: ignore[reportUnknownMemberType]
            return closed
        except LedgerUnreachable as exc:
            lost = exc
    lost.args = (f"{lost}; {AGAIN}",)
    raise lost


def _kept(path: Path, asked: dict[str, Any]) -> str:
    """The operation an unanswered run of this same close left, or an empty text."""
    try:
        left: Any = json.loads(path.read_text(encoding="utf-8"))
        same = {key: left[key] for key in asked} == asked
        return str(left["operation"]) if same else ""
    except (OSError, ValueError, KeyError, TypeError):
        return ""
