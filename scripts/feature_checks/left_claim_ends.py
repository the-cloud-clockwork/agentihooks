"""Live check that the installed hive code starts a task whose claim another hive left without a reservation, and leaves
alone one whose reservation that hive still holds, played on a bus in memory."""

import io
import json
from contextlib import redirect_stderr
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

SWARM, LANE, OWNER = "probe", "eng", "owner"


def _taken(reserved: bool) -> bool:
    """Whether another hive asks for the task while its beating owner holds the reservation of its claim or not."""
    from scripts.events import memory
    from scripts.events.config import BusConfig, QueuePolicy
    from scripts.events.envelope import Envelope
    from scripts.hive import presence, spoke
    from scripts.swarm import readiness

    policy = QueuePolicy()
    now = 10 * policy.ack_wait_ms
    row: dict[str, Any] = {"id": "task", "title": "task", "phase": "p", "lane": LANE, "state": "open"}
    doc: dict[str, Any] = {"tasks": [row], "phases": [{"id": "p", "title": "p", "depends_on": []}]}
    view = readiness.Snapshot(SWARM, {"task": row}, doc, {}, "", lambda _task: False, lambda _task: True)
    event = Envelope(
        "offer", "task.ready", SWARM, "task", "task", 0, now, "probe", {"lane": LANE, "generation": 0, "quota": {}}
    )
    tasks = MagicMock()
    tasks.request.return_value = None
    config = spoke.SpokeConfig(SimpleNamespace(slug=SWARM), LANE, "other", policy)
    measured = {"cpus": 32, "load5": 0, "available_mb": 60_000, "total_mb": 64_000}
    bus = memory.open_bus(BusConfig(), clock=lambda: now)
    try:
        scoped = bus.for_swarm(SWARM)
        beat = {"heartbeat_ms": now, "expires_ms": now + presence.TTL_MS}
        scoped.state(presence.BUCKET).create(OWNER, json.dumps(beat).encode())
        mark = json.dumps({"owner": OWNER, "state": "claimed"}).encode()
        scoped.state("spoke-work").create(spoke.claim_key(event), mark)
        if reserved:
            key = spoke.reservation_key([SWARM, LANE, OWNER], "")
            held = json.dumps({"event": event.to_dict(), "attempt": 1}).encode()
            scoped.state("spoke-pending").create(key, held)
        scoped.queue(readiness.queue_name(SWARM, LANE), policy).offer(event)
        taker = spoke.Spoke(config, bus, MagicMock(), tasks, lambda: measured, lambda: now, lambda: view)
        with redirect_stderr(io.StringIO()):
            taker.poll()
    finally:
        bus.close()
    return bool(tasks.request.called)


def ends() -> bool:
    return _taken(reserved=False) and not _taken(reserved=True)
