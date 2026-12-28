"""The expiry of a ledger's old alerts written on their own stored rows."""

from typing import Any

from scripts.swarm_ledger import ledger_alerts

from . import mutation, task_write
from .entry import thawed
from .rows import assemble, encode  # pyright: ignore[reportUnknownVariableType]
from .sqlite import ROOT, Missing

Doc = dict[str, Any]
PARTS: task_write.Parts = (
    ["alerts"],
    ["size"],
    *(["_meta", key] for key in task_write.META),
    ["_meta", "stamps", "alerts"],
)
REQUIRED: list[str] = [encode(list(parts)) for parts in (*task_write.REQUIRED, ("_meta", "stamps"))]


def expire(repository: Any, connection: Any, slug: str) -> bool:
    """End the alerts past their hour as the open write transaction sees them, writing nothing when none is; False,
    with nothing written, when the ledger misses a part only the whole write creates."""
    rows = task_write.read(connection, slug, PARTS)
    if ROOT not in rows:
        raise Missing(slug)
    state: Doc = assemble(rows)  # pyright: ignore[reportAssignmentType]
    at: int = repository.domain.now_ms()
    alerts: list[Doc] = state.get("alerts") or []
    if not any(ledger_alerts.expired(alert, at) for alert in alerts):  # pyright: ignore[reportUnknownMemberType]
        return True
    if not state["_meta"].get("created_at") or len(task_write.stored_at(connection, slug, REQUIRED)) < len(REQUIRED):
        return False
    before: Doc = thawed(state)  # pyright: ignore[reportAssignmentType]
    state["_meta"]["events"] = repository.event_log(connection, slug)
    _, ctx = mutation.narrow(slug, state, repository.domain, None, None)
    task_write.persist(repository, connection, slug, (rows, task_write.partial_containers(PARTS)), (before, state), ctx)
    return True
