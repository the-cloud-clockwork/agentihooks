"""Live check that a front door whose finished handoff his keep going took back is counted as a live master again, and is
not after his handoff word, beside a seated successor or once it was ended for another reason, asked of the installed
code over one agent record."""

from collections.abc import Callable
from typing import Any, cast
from unittest.mock import Mock, patch

SLUG = "probe"
SEAT = f"master@{SLUG}"
NAME, SUCCESSOR = "master@abcdef-0001", "master@abcdef-0002"
HANDED_AT, SAID_AT, NOW = 1, 2, 3


class _Marks(dict[str, Any]):
    """The keys of one swarm that the handoff marks live in."""

    def set(self, key: str, value: Any, **_options: Any) -> None:
        self[key] = value

    def delete(self, *keys: str) -> None:
        for key in keys:
            self.pop(key, None)

    def hmget(self, _key: str, names: list[str]) -> list[None]:
        return [None for _ in names]


def _counted(word: str, successor: bool = False, ended: bool = False) -> bool:
    """Whether the master sits as a live one after its handoff finished and his last word was ``word``."""
    from scripts.inbox.seats import Occupancy
    from scripts.swarm import idle, lease, master_stall, operator_grace, typed_time
    from scripts.swarm.execution import ExecutionRegistry
    from scripts.swarm.store import MASTER, AgentRecord
    from scripts.swarm_v2 import masters

    fields: dict[str, Any] = {"seat": SEAT, "state": "working", "started_at": 1}
    master = AgentRecord(NAME, MASTER, MASTER, execution_id=SLUG, generation=1, **fields)
    beside = [AgentRecord(SUCCESSOR, MASTER, MASTER, **fields)] if successor else []
    doc: dict[str, Any] = {"executions": {SLUG: master.row()}, "archive": {}, "intents": {}}

    def fenced(_store: object, _slug: str, _epoch: object, change: Callable[[dict[str, Any]], Any]) -> Any:
        return change(doc)

    def current() -> AgentRecord:
        return AgentRecord(**doc["executions"][SLUG])

    def agents(_slug: str) -> list[AgentRecord]:
        return [current(), *beside]

    def heads(_slug: str) -> dict[str, AgentRecord]:
        return {SEAT: current()}

    def key(*parts: str) -> str:
        return ":".join(parts)

    store: Any = Mock(redis=_Marks())
    registry = ExecutionRegistry(store)
    store.key.side_effect = key
    store.agents.side_effect = agents
    store.seats.left.return_value = False
    store.seats.occupants.return_value = {SEAT: Occupancy(NAME, 1)}
    store.execution_occupants.side_effect = heads
    store.put_agent.side_effect = registry.update
    store.revive_agent.side_effect = registry.revive
    seats: Any = Mock()
    seats.return_value.occupants.return_value = {SEAT: Occupancy(SUCCESSOR if successor else NAME, 1)}
    seats.return_value.exits.return_value = {NAME: {}, SUCCESSOR: {}}
    with (
        patch.object(lease, "fenced", fenced),
        patch.object(idle, "last_order", return_value=(SAID_AT, word)),
        patch.object(typed_time, "last_word", return_value=idle.NO_WORD),
        patch.object(typed_time, "keep_handed"),
        patch.object(operator_grace, "held", return_value=False),
        patch.object(operator_grace.exits, "settle"),
        patch.object(masters, "SeatRegistry", seats),
        patch.object(master_stall, "envelope"),
        patch.object(master_stall, "transfers"),
        patch.object(master_stall, "pass_state", return_value={"tasks": []}),
    ):
        operator_grace.hand_off(store, SLUG, master, HANDED_AT)
        operator_grace.take_back(store, SLUG, NAME, NOW)
        if ended:
            master_stall.recycle(SLUG, store, Mock(), current(), "", NOW, master_stall.STALLED)
            operator_grace.take_back(store, SLUG, NAME, NOW)
        found: dict[str, str] = cast(Any, masters).held(store.redis, SLUG, agents(SLUG))
        return found.get(SEAT) == NAME


def counted() -> bool:
    """Whether his keep going, and only that, makes the master count again."""
    from scripts.swarm import idle

    others = [_counted(idle.HANDOFF), _counted(idle.KEEP, successor=True), _counted(idle.KEEP, ended=True)]
    return _counted(idle.KEEP) and not any(others)
