"""Live check that a slow pass of the installed hub leaves every waiting work offer in line, played on a queue in memory."""

import io
from collections.abc import Callable
from contextlib import redirect_stderr
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

SLOW_MS = 58_000


def kept() -> bool:
    """Whether two waiting tasks are still offered beside a better one that came two minutes after a slow pass began."""
    from scripts.events import memory
    from scripts.events.config import BusConfig, QueuePolicy
    from scripts.events.envelope import Envelope
    from scripts.hub.readiness import Readiness
    from scripts.swarm import readiness
    from scripts.swarm_ledger.repository import hierarchy

    now = [0]
    rows: list[dict[str, Any]] = [
        {"id": name, "title": name, "phase": "p", "lane": "eng", "state": "open"} for name in ("first", "second")
    ]

    def snapshot(slug: str) -> readiness.Snapshot:
        doc: dict[str, Any] = {"tasks": rows, "phases": [{"id": "p", "title": "p", "depends_on": []}]}
        found = {row["id"]: row for row in rows}
        graph = hierarchy.project(doc)[0]
        return readiness.Snapshot(slug, found, doc, graph, "", lambda _task: False, lambda _task: True)

    withdraw, slow = memory.MemoryWorkQueue.withdraw, iter([SLOW_MS])

    def slow_once(queue: memory.MemoryWorkQueue, stale: Callable[[Envelope], bool]) -> int:
        now[0] += next(slow, 0)
        return withdraw(queue, stale)

    config = BusConfig()
    bus = memory.open_bus(config, clock=lambda: now[0])
    source = SimpleNamespace(slugs=lambda: ["probe"], snapshot=snapshot)
    hub = Readiness(cast(Any, bus), cast(Any, source), clock=lambda: now[0])
    try:
        with patch.object(memory.MemoryWorkQueue, "withdraw", slow_once), redirect_stderr(io.StringIO()):
            hub.poll()
            rows.append({**rows[0], "id": "better", "title": "better", "rank": "urgent"})
            now[0] = config.dedupe_window_ms
            hub.poll()
        queue = bus.queue(readiness.queue_name("probe", "eng"), QueuePolicy())
        taken = [queue.take(0) for _ in rows]
    finally:
        bus.close()
    return {delivery.event.key for delivery in taken if delivery} == {"first", "second", "better"}
