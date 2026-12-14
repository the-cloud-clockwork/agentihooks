"""The pending_scope steps of the tick."""

from collections.abc import Callable
from typing import Any

from scripts.swarm.ledger_events import SENDER
from scripts.tick import registry
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, hook_domains, pass_domains
from scripts.tick.steps.host import held, viewed

NEEDS = frozenset({"tick view"})
READS = pass_domains("view") | hook_domains("doc")


def _settled_fields(pending: list[str]) -> dict[str, Any]:
    """The task_update fields that consume an observed pending scope batch, carrying its latest description."""
    fields: dict[str, Any] = {"pending_scope": [], "pending_comments": {}}
    if pending:
        fields["description"] = pending[-1]
    return fields


def _settled_text(task_id: str, pending: list[str], comments: dict[str, dict[str, str]]) -> str:
    """The one message that discloses every piece a release carries, descriptions then comments, in order held."""
    pieces = [*pending, *(entry["text"] for entry in comments.values())]
    lines = "\n".join(f"- {piece}" for piece in pieces)
    return f"Scope held on tasks/{task_id} while its pull request checks ran is released:\n{lines}"


def _settled_scope(
    ledger: Any,
    inbox: Any,
    slug: str,
    task: dict[str, Any],
    pending: list[str],
    comments: dict[str, dict[str, str]],
) -> str:
    """Consume the observed pending scope batch atomically, keeping any later addition, and tell the claimant in
    one message only once the consume lands; an addition made after the batch was read holds for the next pass."""
    updated = ledger.update_task(
        slug,
        task["id"],
        _settled_fields(pending),
        by=SENDER,
        if_match={"pending_scope": pending, "pending_comments": comments},
    )
    if updated.get("pending_scope") or updated.get("pending_comments"):
        return ""
    claimant = task.get("claimed_by")
    if claimant:
        inbox.send(SENDER, claimant, _settled_text(task["id"], pending, comments))
    return f"released pending scope on tasks/{task['id']}"


def _deliver_pending_scope(tick: Any, get: Callable[[str], Any]) -> list[str]:
    """Return the actions of the deliver pending scope step, given the tick module and a reader of the pass state."""
    doc, view, ledger, inbox, slug = get("doc"), get("view"), get("ledger"), get("inbox"), get("slug")
    lines: list[str] = []
    for task in doc.get("tasks", []):
        pending: list[str] = task.get("pending_scope") or []
        comments: dict[str, dict[str, str]] = task.get("pending_comments") or {}
        if not pending and not comments:
            continue
        if task.get("state") == "pr" and task.get("pr_url"):
            found = view(task["pr_url"])
            if found is None or found.running or found.checks_pending:
                continue
        if line := _settled_scope(ledger, inbox, slug, task, pending, comments):
            lines.append(line)
    return lines


registry.register(
    CallStep(
        "deliver pending scope",
        "wrapper events",
        held(viewed("deliver pending scope", _deliver_pending_scope)),
        needs=NEEDS,
        reads=READS,
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset(),
        feature="deliver-pending-scope-on-settle",
    )
)
