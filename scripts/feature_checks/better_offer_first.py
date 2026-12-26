"""Live check that an urgent task offered a second after two normal ones is taken first, and each of the three once."""

from typing import TYPE_CHECKING, Any, cast

from scripts.events import memory
from scripts.events.bus import Bus
from scripts.events.config import BusConfig, QueuePolicy

if TYPE_CHECKING:
    from scripts.swarm import readiness

SLUG = "probe"
NORMAL: list[dict[str, Any]] = [{"id": name, "phase": "p1", "state": "open", "lane": "eng"} for name in ("n1", "n2")]
URGENT: dict[str, Any] = {**NORMAL[0], "id": "urgent", "rank": "urgent"}


def _admits(task: dict[str, Any]) -> bool:
    return True


def _view(tasks: list[dict[str, Any]]) -> "readiness.Snapshot":
    from scripts.swarm import readiness
    from scripts.swarm_ledger.repository import hierarchy

    doc: dict[str, Any] = {"tasks": tasks, "phases": [{"id": "p1", "depends_on": []}]}
    rows = {task["id"]: task for task in tasks}
    graph: dict[str, Any] = cast(Any, hierarchy).project(doc)[0]
    return readiness.Snapshot(SLUG, rows, doc, graph, "", lambda _: False, _admits)


def taken_first() -> bool:
    from scripts.swarm import readiness

    now = 1_000
    bus = cast(Bus, memory.open_bus(BusConfig(), clock=lambda: now))
    try:
        readiness.publish(bus, _view(NORMAL), now)
        now += 1_000
        readiness.publish(bus, _view([*NORMAL, URGENT]), now)
        queue = bus.queue(readiness.queue_name(SLUG, "eng"), QueuePolicy())
        taken: list[str] = []
        while (delivery := queue.take(0)) is not None:
            taken.append(delivery.event.key)
            delivery.ack()
        return taken == ["urgent", "n1", "n2"]
    finally:
        bus.close()
