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


def _settled_scope(ledger: Any, inbox: Any, slug: str, task: dict[str, Any], pending: list[str]) -> str:
    """Apply the last pending scope text as the task's description, clear its pending scope, tell its claimant."""
    ledger.update_task(slug, task["id"], {"description": pending[-1], "pending_scope": []}, by=SENDER)
    claimant = task.get("claimed_by")
    text = f"Scope held on tasks/{task['id']} while its pull request checks ran is released:\n" + "\n".join(
        f"- {piece}" for piece in pending
    )
    if claimant:
        inbox.send(SENDER, claimant, text)
    return f"released pending scope on tasks/{task['id']}"


def _deliver_pending_scope(tick: Any, get: Callable[[str], Any]) -> list[str]:
    """Return the actions of the deliver pending scope step, given the tick module and a reader of the pass state."""
    doc, view, ledger, inbox, slug = get("doc"), get("view"), get("ledger"), get("inbox"), get("slug")
    lines: list[str] = []
    for task in doc.get("tasks", []):
        pending: list[str] = task.get("pending_scope") or []
        if not pending:
            continue
        if task.get("state") == "pr" and task.get("pr_url"):
            found = view(task["pr_url"])
            if found is None or not found.resolved:
                continue
        lines.append(_settled_scope(ledger, inbox, slug, task, pending))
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
