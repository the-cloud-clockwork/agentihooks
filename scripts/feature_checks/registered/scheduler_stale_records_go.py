from collections.abc import Callable
from typing import Any, cast
from unittest.mock import patch

from scripts.events.config import BusConfig
from scripts.events.memory import MemoryBus
from scripts.scheduler.core import Scheduler


def preserved() -> bool:
    scheduler = Scheduler(MemoryBus(BusConfig(backend="memory"), lambda: 0).state("probe"), namespace="probe")
    cancelled = scheduler.timer(owner="operator", payload="cancelled", delay=1, now=0)
    cancelled.start(now=0)
    document = cast(Callable[[], dict[str, Any]], scheduler.document)
    records = cast(Callable[[], list[dict[str, Any]]], scheduler.records)
    update = cast(Callable[[str, Callable[[dict[str, Any]], None]], None], scheduler.update)
    raced = False

    def cancel_after_snapshot() -> dict[str, Any]:
        nonlocal raced
        snapshot = document()
        if not raced and snapshot["entries"][cancelled.id]["state"] == "pending":
            raced = True
            cancelled.cancel()
        return snapshot

    with patch.object(scheduler, "document", side_effect=cancel_after_snapshot):
        scheduler.run_due(now=1)
    if not raced or cancelled.state != "cancelled":
        return False
    stale = scheduler.timer(owner="operator", payload="stale history", at=100, now=0)
    update(stale.id, lambda row: row.update(state="stale"))
    live = scheduler.timer(owner="operator", payload="still due", at=4000, now=0)
    live.start(now=0)
    scheduler.run_due(now=3699)
    before = {row["id"]: row for row in records()}
    if stale.id not in before or live.id not in before:
        return False
    scheduler.run_due(now=3700)
    after = {row["id"]: row for row in records()}
    return stale.id not in after and live.id in after and after[live.id]["state"] == "active"


check = preserved
