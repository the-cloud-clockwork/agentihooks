"""The rows a plan trace reads, in the shape of the ledger document: its own task with the comments, its phase, the
overview, every task cut to the fields that tell which tasks share a plan slice, and the plan rows of a sliced task."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scripts.swarm.ledger_client import LedgerClient

FIELDS = ("id", "state", "phase", "plan_lines", "plan_slice", "plan_url", "slice", "merged_into")


def document(ledger: "LedgerClient", slug: str, task_id: str) -> dict[str, Any]:
    """What the trace, the plan check and the intent judge of one task read from the ledger, without the rest of it."""
    found = ledger.parts(slug, "overview", *([f"tasks/{task_id}"] if task_id else []))
    held: list[dict[str, Any]] = found.get("tasks") or []
    own = held[0] if held else {}
    keys = [f"phases/{own['phase']}"] if own.get("phase") else []
    if own.get("plan_lines") or own.get("split"):
        keys += ["plans", "artifacts"]
    linked = ledger.parts(slug, *keys) if keys else {}
    rows = ledger.listed(slug, "tasks", FIELDS)
    return {"phases": [], **found, **linked, "tasks": [own if row["id"] == own.get("id") else row for row in rows]}
