"""Focus id push: once per focus push period every live agent of a swarm gets one information only inbox item holding
only task ids, the open focused ids the focus admits first, then the open urgent and operator ordered ids."""

import hashlib
from collections.abc import Iterable
from typing import Any

from scripts.inbox.store import DuplicateItem, InboxStore
from scripts.swarm import freeze, orders
from scripts.swarm.store import AgentRecord
from scripts.swarm_ledger.repository import hierarchy

SENDER = "swarm"
REF = "focus-push"
MARK = "focus-push"
URGENT = "urgent"
FINISHED = "finished"
MINUTE_MS = 60_000


def ids(doc: dict[str, Any]) -> list[str]:
    """Return the open focused task ids of the ledger ``doc`` the focus admits, then its open urgent and operator
    ordered task ids, each once, in ledger order inside each group."""
    rows: list[dict[str, Any]] = doc.get("tasks") or []
    tasks = [task for task in rows if not orders.closed(task)]
    graph: dict[str, Any] = hierarchy.project(doc)[0]  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    admitted = freeze.admitted(doc, graph) or frozenset()
    ordered = orders.stamps(doc)
    focused = [task["id"] for task in tasks if task["id"] in admitted]
    priority = [task["id"] for task in tasks if task.get("rank") == URGENT or task["id"] in ordered]
    return list(dict.fromkeys([*focused, *priority]))


def due(last: str | None, minutes: int, now_ms: int) -> bool:
    """Return whether a push is due: the push is on and none was kept, or a whole period has passed since it."""
    return minutes > 0 and (not last or now_ms - int(last) >= minutes * MINUTE_MS)


def item_id(slug: str, name: str, last: str | None) -> str:
    """Return the id of the push to agent ``name`` after the push kept at ``last``, the same until the next is kept."""
    return hashlib.sha256(f"{REF}:{slug}:{name}:{last or ''}".encode()).hexdigest()[:12]


def push(inbox: InboxStore, slug: str, agents: Iterable[AgentRecord], found: list[str], last: str | None) -> list[str]:
    """Send every live agent one information only item holding only the ids ``found``, skipping an agent that already
    has this period's item; return one action line per item sent."""
    text = " ".join(found)
    lines: list[str] = []
    for agent in agents:
        if agent.state == FINISHED:
            continue
        pushed = item_id(slug, agent.name, last)
        try:
            item = inbox.send(SENDER, agent.name, text, ref=f"{REF}:{pushed}", fyi=True, item_id=pushed)
        except DuplicateItem:
            continue
        lines.append(f"pushed the focus ids to {agent.name} as message {item.id}")
    return lines
