"""What an agent and a master read about the numbered swarm lanes: the intent of a task's lane and the open lanes."""

import os
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from scripts.storage.errors import StoreError
from scripts.swarm import ledger_client, ledger_read, orders, swarm_lanes
from scripts.swarm.store import MASTER, SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_link, ledger_swarm_lane, storage
from scripts.swarm_ledger.repository.folder import ledger_folder

WORK, OPEN = "swarm_lane_line", "swarm_lanes"
NOW = "Swarm lanes with open work now:"
AT_HANDOFF = "Swarm lanes with open work at the handoff:"
ROWS = ("tasks", "phases")


def lines(doc: dict[str, Any], weights: Sequence[int], intents: Mapping[int, str]) -> list[str]:
    """One line per lane with unfinished work in scope, by its weight, task count and intent; none when only lane 1
    holds work."""
    dropped = {task["id"] for task in doc.get("tasks", []) if orders.closed(task)}
    held = Counter(lane for task_id, lane in swarm_lanes.work_lanes(doc).items() if task_id not in dropped)
    if not held.keys() - {ledger_swarm_lane.DEFAULT}:
        return []
    return [_line(lane, held[lane], weights[lane - 1], intents.get(lane, "")) for lane in sorted(held)]


def _line(lane: int, count: int, weight: int, intent: str) -> str:
    head = f"Swarm lane {lane}, weight {weight}, {count} unfinished task{'' if count == 1 else 's'}"
    return f"{head}: {intent}" if intent else head


def work(lane: int, intents: Mapping[int, str]) -> str:
    """The line of an agent on work of that lane; empty for lane 1 and for a lane without an intent."""
    intent = "" if lane == ledger_swarm_lane.DEFAULT else intents.get(lane, "")
    return f"Swarm lane {lane}: {intent}" if intent else ""


def read(slug: str, settings: Callable[[], SwarmConfig]) -> list[str]:
    """The open lanes of a stored ledger, its tasks and the settings read only when a row is set to lane 2 or 3; none
    when either cannot be read."""
    try:
        if _only_first(slug):
            return []
        config = settings()
        return lines(_document(slug), config.lane_weights, config.lane_intents)
    except (SwarmError, StoreError, storage.Error, OSError):
        return []


def _only_first(slug: str) -> bool:
    """Whether the stored rows are here to ask and none is set to lane 2 or 3."""
    if ledger_link.remote(os.environ) and not storage.shared():
        return False
    marks = storage.read_flags(ledger_folder(os.environ), slug, ROWS, (ledger_swarm_lane.FIELD,))
    return all(row.get(ledger_swarm_lane.FIELD) in (None, 1) for rows in marks.values() for row in rows)


def _document(slug: str) -> dict[str, Any]:
    """The tasks and phases of the ledger: the tick's held view or a whole read when it is hosted, else its own rows."""
    if ledger_link.remote(os.environ):
        return ledger_client.pass_state(ledger_client.LedgerClient(), slug)
    found: dict[str, Any] = ledger_read.parts(slug, *ROWS)
    return found


def for_seat(config: SwarmConfig, lane: str) -> dict[str, list[str]]:
    """The open lanes a master's launch carries on its task; nothing for any other seat."""
    found = read(config.slug, lambda: config) if lane == MASTER else []
    return {OPEN: found} if found else {}


def titled(title: str, found: Sequence[str]) -> list[str]:
    return [title, *found] if found else []
