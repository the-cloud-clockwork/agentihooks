from __future__ import annotations

import tempfile
from dataclasses import replace
from pathlib import Path

from hooks.lifecycle import owned
from hooks.lifecycle.liveness import take_snapshot
from scripts.feature_checks.owned_leftover import drained, logged, plant, running, waited

KIND = "tool-server"


def swept(root: Path, counts: dict[int, int], later: float) -> dict[int, str]:
    snap = take_snapshot()
    for record in owned.read_records(root):
        pid = record["identity"]["pid"]
        owned.publish_clients(record["id"], pid, counts[pid], home=root)
    report = owned.sweep_owned(replace(snap, uptime=snap.uptime + later), root, act=True)
    return {row["identity"]["pid"]: row["reason"] for row in report["records"]}


def ended(root: Path) -> bool:
    idle, busy = plant(root, "idle", KIND), plant(root, "busy", KIND)
    counts = {idle: 0, busy: 1}
    if swept(root, counts, 0) != {idle: "owner gone, confirmation grace remains", busy: "client connected"}:
        return False
    swept(root, counts, 1000)
    return (
        waited(lambda: not running(idle))
        and ("term", "owner gone and no client") in logged(root, idle)
        and running(busy)
        and logged(root, busy)[-1] == ("keep", "client connected")
    )


def probe() -> bool:
    with tempfile.TemporaryDirectory() as folder:
        try:
            return ended(Path(folder))
        finally:
            drained(Path(folder))
