"""The pending_scope steps of the tick."""

from collections.abc import Callable
from typing import Any
from uuid import uuid4

from scripts.swarm import delivery_scope
from scripts.swarm.delivery_scope import Piece
from scripts.swarm_ledger import ledger_kinds
from scripts.tick import registry
from scripts.tick.deadline import Deadline
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, hook_domains, pass_domains
from scripts.tick.steps.host import held, resumed, viewed

NEEDS = frozenset({"tick view"})
READS = pass_domains("view") | hook_domains("doc")


def _settled_fields(pending: list[Piece]) -> dict[str, Any]:
    """The task_update fields that consume an observed pending scope batch, carrying its latest description."""
    fields: dict[str, Any] = {"pending_scope": [], "pending_comments": {}}
    if pending:
        fields["description"] = delivery_scope.piece_text(pending[-1])
    return fields


def _piece_line(piece: Piece) -> str:
    """The line of one held piece: a plain one as held, a named one behind its writer with its further lines indented."""
    if isinstance(piece, str):
        return f"- {piece}"
    return f"- {piece['by']} wrote: " + "\n  ".join(piece["text"].splitlines())


def _settled_text(task_id: str, pending: list[Piece], comments: dict[str, dict[str, str]]) -> str:
    """The one message that discloses every piece a release carries, descriptions then comments, in order held."""
    lines = "\n".join(_piece_line(piece) for piece in [*pending, *comments.values()])
    return f"Scope held on tasks/{task_id} while its pull request checks ran is released:\n{lines}"


def _send_release(tools: Tools, deadline: Deadline, task_id: str, release: dict[str, str]) -> str:
    tools.inbox.send(release["address"], release["text"], item_id=release["id"], deadline=deadline)
    updated = tools.ledger.update_task(
        task_id, {"pending_release": {}}, if_match={"pending_release": release}, deadline=deadline
    )
    if updated.get("pending_release"):
        return ""
    return f"released pending scope on tasks/{task_id}"


def _settled_scope(
    tools: Tools,
    deadline: Deadline,
    task: dict[str, Any],
    pending: list[Piece],
    comments: dict[str, dict[str, str]],
) -> str:
    release = (
        {"id": uuid4().hex, "address": task["claimed_by"], "text": _settled_text(task["id"], pending, comments)}
        if task.get("claimed_by")
        else {}
    )
    updated = tools.ledger.update_task(
        task["id"],
        {**_settled_fields(pending), "pending_release": release},
        if_match={"pending_scope": pending, "pending_comments": comments, "pending_release": {}},
        deadline=deadline,
    )
    if updated.get("pending_scope") or updated.get("pending_comments") or updated.get("pending_release") != release:
        return ""
    if release:
        return _send_release(tools, deadline, task["id"], release)
    return f"released pending scope on tasks/{task['id']}"


def _deliver_pending_scope(tick: Any, get: Callable[[str], Any]) -> list[str]:
    doc, view, tools, deadline = get("doc"), get("view"), get("tools"), get("deadline")
    lines: list[str] = []
    for task in doc.get("tasks", []):
        if release := task.get("pending_release"):
            if line := _send_release(tools, deadline, task["id"], release):
                lines.append(line)
            continue
        pending: list[Piece] = task.get("pending_scope") or []
        comments: dict[str, dict[str, str]] = task.get("pending_comments") or {}
        if not pending and not comments:
            continue
        url: str = task.get("pr_url") or ""
        if task.get("state") == "pr" and url and not ledger_kinds.COMMIT_LINK.fullmatch(url):
            found = view(url)
            if found is None or found.running or found.checks_pending:
                continue
        if line := _settled_scope(tools, deadline, task, pending, comments):
            lines.append(line)
    return lines


registry.register(
    CallStep(
        "deliver pending scope",
        "wrapper events",
        held(resumed("deliver pending scope", viewed("deliver pending scope", _deliver_pending_scope))),
        needs=NEEDS,
        reads=READS,
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"ledger", "inbox"}),
        feature="deliver-pending-scope-on-settle",
    )
)
