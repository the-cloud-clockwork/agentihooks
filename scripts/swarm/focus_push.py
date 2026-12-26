"""Focus id push: once per focus push period every live master and every live agent holding no claimed task gets one
information only inbox item, a fixed heading over the open focused ids the focus admits, then the open urgent and
operator ordered ids."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from scripts.inbox.outbox import stable_id
from scripts.inbox.store import InboxError
from scripts.swarm import freeze, orders
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_ledger.repository import hierarchy
from scripts.tick.deadline import Deadline
from scripts.tick.ports.contracts import Inbox

REF = "focus-push"
MARK = "focus-push"
PENDING = f"{MARK}-pending"
KEPT_OFF = f"{PENDING}-off"
OFF = f"{MARK}-off"
URGENT = "urgent"
MASTER = "master"
HEADING = "Focused, urgent and operator ordered task ids. A seat holding a claimed task keeps working it."
MINUTE_MS = 60_000


@dataclass
class PendingPush:
    at: int
    found: list[str]
    recipients: list[str]


def ids(doc: dict[str, Any]) -> list[str]:
    """Return the open focused task ids of the ledger ``doc`` the focus admits, then its open urgent and operator
    ordered task ids, each once, in ledger order inside each group."""
    rows: list[dict[str, Any]] = doc.get("tasks") or []
    tasks = [task for task in rows if not orders.closed(task)]
    graph: dict[str, Any] = hierarchy.project(doc)[0]  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    admitted = freeze.admitted(doc, graph) or frozenset[str]()
    ordered = orders.stamps(doc)
    focused = [task["id"] for task in tasks if task["id"] in admitted]
    priority = [task["id"] for task in tasks if task.get("rank") == URGENT or task["id"] in ordered]
    return list(dict.fromkeys([*focused, *priority]))


def due(last: str | None, minutes: int, now_ms: int) -> bool:
    """Return whether a push is due: the push is on and none was kept, or a whole period has passed since it."""
    return minutes > 0 and (not last or now_ms - int(last) >= minutes * MINUTE_MS)


def recipient(agent: AgentRecord) -> bool:
    """Return whether ``agent`` gets the focus ids: a live master, or a live agent holding no claimed task."""
    return agent.state not in TERMINAL_STATES and (agent.lane == MASTER or not agent.task)


def push(inbox: Inbox, deadline: Deadline, agents: Iterable[AgentRecord], found: list[str], at: int) -> list[str]:
    """Send every live master and every live agent holding no claimed task one information only item, the fixed
    heading over the ids ``found``, through the inbox port while ``deadline`` holds, its ref naming the push time ``at``
    so no earlier item's seen mark closes it and its id fixed by agent and push time so a repeat writes no second item,
    an inbox refusal for one agent leaving the others their item; return one action line per agent tried."""
    text = "\n".join([HEADING, " ".join(found)])
    ref = f"{REF}:{at}"
    lines: list[str] = []
    for agent in agents:
        if not recipient(agent):
            continue
        try:
            inbox.send(agent.name, text, deadline=deadline, ref=ref, fyi=True, item_id=stable_id(ref, agent.name))
        except InboxError as exc:
            lines.append(f"could not push the focus ids to {agent.name}: {exc}")
            continue
        lines.append(f"pushed the focus ids to {agent.name}")
    return lines


def _redis(store: RedisStore) -> Any:
    return store.redis  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def store_settings(store: RedisStore, slug: str, changes: dict[str, Any], defaults: dict[str, Any]) -> SwarmConfig:
    """Store the swarm settings ``changes`` and the ``defaults`` no operator set; when the changes set the focus push
    period to zero, move its off mark so a running pass drops the push it holds, and drop the kept push with the off
    mark it was kept under at once."""
    config = store.apply(slug, changes, defaults)
    if changes.get("focus_push_minutes") == 0:
        redis = _redis(store)
        redis.incr(store.key(slug, OFF))
        redis.delete(store.key(slug, PENDING), store.key(slug, KEPT_OFF))
    return config
