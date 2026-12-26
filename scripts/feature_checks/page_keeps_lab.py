"""Live check that the estimates of the ledger health probe and the ledger watchdog carry the stored CI lab reading the
swarm page shows, played by the installed code over a store and a ledger held in memory."""

import json
import time
from types import SimpleNamespace
from typing import Any

SLUG = "probe"
READING: dict[str, Any] = {"url": "https://lab:8800", "at": 1, "capacity": {"classes": {}}, "error": "", "error_at": 0}


def kept() -> bool:
    """Whether every estimate the health probe and the watchdog send still holds the lab reading."""
    from scripts.swarm import lab_capacity, ledger_probe, ledger_watchdog, time_left

    sent: list[object] = []

    def key(slug: str, name: str) -> str:
        return f"{slug}:{name}"

    def stored(name: str) -> str | None:
        return json.dumps(READING) if name == key(SLUG, lab_capacity.KEY) else None

    def metadata(slug: str) -> dict[str, object]:
        return {}

    def estimate(slug: str, slots: object, ci_minutes: object, lab: object = None) -> None:
        sent.append(lab)

    store = SimpleNamespace(redis=SimpleNamespace(get=stored), key=key)
    ledger = SimpleNamespace(metadata=metadata, time_left=estimate)
    inputs = time_left.inputs_of(store, SLUG, None)
    ledger_probe.measure(ledger, SLUG, inputs)
    ledger_watchdog.writes(ledger, SLUG, inputs, time.monotonic)
    return sent == [READING] * (1 + ledger_watchdog.WRITES)
