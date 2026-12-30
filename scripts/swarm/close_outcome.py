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
AGAIN = (
    "the close may be saved already: run the same command again, it reads the saved outcome and closes nothing twice"
)


def close(ledger: LedgerClient, slug: str, task_id: str, fields: dict[str, Any], by: str) -> dict[str, Any]:
    """The task as the close with ``fields`` leaves it, or the ledger's refusal. A lost answer is asked for once more
    here and again by the next run, whose operation the task's work folder keeps until then. A different close that
    ``by`` left unanswered is read first: a saved one ends the task, a refused one makes way for this close."""
    path = ledger_workspace.folder(slug, task_id) / FILE
    left = _kept(path, by)
    if left and left["fields"] != fields:
        try:
            return _settled(path, ledger, slug, task_id, left)
        except LedgerUnreachable:
            raise
        except SwarmError:
            left = {}
    asked = left or {"by": by, "fields": fields, "operation": f"task_update-{uuid.uuid4().hex}"}
    return _settled(path, ledger, slug, task_id, asked)


def _settled(path: Path, ledger: LedgerClient, slug: str, task_id: str, asked: dict[str, Any]) -> dict[str, Any]:
    """The answer to the close ``asked``, which ``path`` keeps from before it is sent until the ledger answers it."""

    def answer() -> dict[str, Any]:
        with ledger_client.sent_as(asked["operation"]):
            return ledger.update_task(slug, task_id, asked["fields"], by=asked["by"])

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asked), encoding="utf-8")
    try:
        try:
            closed = answer()
        except LedgerUnreachable:
            closed = answer()
    except LedgerUnreachable as exc:
        raise LedgerUnreachable(f"{exc}; {AGAIN}") from exc
    except SwarmError:
        path.unlink(missing_ok=True)
        raise
    path.unlink(missing_ok=True)
    return closed


def _kept(path: Path, by: str) -> dict[str, Any]:
    """The close ``by`` sent and got no answer to, or an empty one."""
    try:
        left: Any = json.loads(path.read_text(encoding="utf-8"))
        return {key: left[key] for key in ("by", "fields", "operation")} if left["by"] == by else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}
