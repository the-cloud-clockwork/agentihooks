"""What an agent and a master read about the numbered swarm lanes: the intent of a task's lane and the open lanes."""

import os
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, cast

from scripts.storage.errors import StoreError
from scripts.swarm import ledger_read, orders, swarm_lanes
from scripts.swarm.store import MASTER, SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_link, ledger_swarm_lane, storage
from scripts.swarm_ledger.repository.folder import ledger_folder

WORK, OPEN = "swarm_lane_line", "swarm_lanes"
NOW = "Swarm lanes with open work now:"
AT_HANDOFF = "Swarm lanes with open work at the handoff:"
ROWS = ("tasks", "phases")


def beyond_first(doc: dict[str, Any]) -> dict[str, int]:
    """The lane of each unfinished task that works in lane 2 or 3, asked only when a row of the ledger is set to one."""
    tasks: list[dict[str, Any]] = doc.get("tasks") or []
    phases: list[dict[str, Any]] = doc.get("phases") or []
    if not _set_beyond_first([*tasks, *phases]):
        return {}
    first = ledger_swarm_lane.DEFAULT
    return {task_id: lane for task_id, lane in swarm_lanes.work_lanes(doc).items() if lane != first}


def _set_beyond_first(rows: Iterable[Mapping[str, object]]) -> bool:
    return any(row.get(ledger_swarm_lane.FIELD) not in (None, ledger_swarm_lane.DEFAULT) for row in rows)


def lines(doc: dict[str, Any], weights: Sequence[int], intents: Mapping[int, str]) -> list[str]:
    """One line per lane with unfinished work in scope, by its weight, task count and intent; none when only lane 1
    holds work."""
    beyond = beyond_first(doc)
    open_tasks = [task["id"] for task in doc.get("tasks", []) if not orders.closed(task)]
    held = Counter(beyond.get(task_id, ledger_swarm_lane.DEFAULT) for task_id in open_tasks)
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


def read(slug: str, settings: Callable[[], SwarmConfig], ledger: Any = None) -> list[str]:
    """The open lanes of a stored ledger, its tasks and the settings read only when a row is set to lane 2 or 3; none
    when either cannot be read."""
    try:
        if _only_first(slug):
            return []
        config = settings()
        return lines(_document(slug, ledger), config.lane_weights, config.lane_intents)
    except (SwarmError, StoreError, storage.Error, OSError):
        return []


def _only_first(slug: str) -> bool:
    """Whether the stored rows are here to ask and none is set to lane 2 or 3."""
    if _remote() and not storage.shared():
        return False
    marks = storage.read_flags(ledger_folder(os.environ), slug, ROWS, (ledger_swarm_lane.FIELD,))
    return not _set_beyond_first(row for rows in marks.values() for row in rows)


def _remote() -> bool:
    return ledger_link.remote(os.environ)  # pyright: ignore[reportUnknownMemberType]


def _document(slug: str, ledger: Any) -> dict[str, Any]:
    """The tasks and phases of the ledger: the tick's held view or a whole read when it is hosted, else its own rows."""
    if _remote():
        from scripts.swarm.ledger_client import LedgerClient, pass_state

        return pass_state(ledger or LedgerClient(), slug)
    return cast(dict[str, Any], ledger_read.parts(slug, *ROWS))  # pyright: ignore[reportUnknownMemberType]


def for_seat(config: SwarmConfig, lane: str, ledger: Any = None) -> dict[str, list[str]]:
    """The open lanes a master's launch carries on its task, a hosted ledger read through the client the caller holds;
    nothing for any other seat."""
    found = read(config.slug, lambda: config, ledger) if lane == MASTER else []
    return {OPEN: found} if found else {}


def titled(title: str, found: Sequence[str]) -> list[str]:
    return [title, *found] if found else []
