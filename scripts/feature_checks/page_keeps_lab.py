"""Live check that the estimates of the ledger health probe and the ledger watchdog carry the stored CI lab reading the
swarm page shows, played by the installed code over a store and a ledger held in memory."""

import json
import time
from types import SimpleNamespace
from typing import Any

SLUG = "probe"
READING = {"url": "http://lab:8800", "at": 1, "capacity": {"classes": {}}, "error": "", "error_at": 0}


def kept() -> bool:
    """Whether every estimate the health probe and the watchdog send still holds the lab reading."""
    from scripts.swarm import lab_capacity, ledger_probe, ledger_watchdog, time_left

    held = {f"{SLUG}:{lab_capacity.KEY}": json.dumps(READING)}
    store = SimpleNamespace(redis=SimpleNamespace(get=held.get), key=lambda slug, name: f"{slug}:{name}")
    sent: list[Any] = []

    def estimate(slug: str, slots: object, ci_minutes: object, lab: object = None) -> None:
        sent.append(lab)

    ledger = SimpleNamespace(metadata=lambda slug: {}, time_left=estimate)
    inputs = time_left.inputs_of(store, SLUG, None)
    ledger_probe.measure(ledger, SLUG, inputs)
    ledger_watchdog.writes(ledger, SLUG, inputs, time.monotonic)
    return sent == [READING] * (1 + ledger_watchdog.WRITES)
