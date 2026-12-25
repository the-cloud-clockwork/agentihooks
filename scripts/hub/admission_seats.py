import json
from collections.abc import Callable
from typing import Any

from scripts.events import factory
from scripts.events.config import BusConfig
from scripts.hive import account_slots


def available(
    slots: list[dict[str, Any]] | None,
    harnesses: tuple[str, ...],
    now: int,
    bucket: Callable[[], Any] | None = None,
) -> bool:
    """Whether a worker's take of an eligible account slot of the hive would be granted, counting every hive as the take
    does, read from bucket() when the caller holds the account slots bucket open, else from a bus opened for this one
    check."""
    if not slots:
        return True
    eligible = [slot for slot in slots if slot["harness"] in harnesses and slot["cap"] is not None and slot["cap"] > 0]
    if not eligible:
        return False
    if bucket is not None:
        return _free(bucket(), eligible, now)
    bus = factory.open_bus(BusConfig.from_environ())
    try:
        return _free(bus.state("account-slots"), eligible, now)
    finally:
        bus.close()


def _free(bucket: Any, eligible: list[dict[str, Any]], now: int) -> bool:
    for slot in eligible:
        entry = bucket.get(account_slots.key(slot["harness"], slot["account"]))
        if entry is None or account_slots.seat_free(json.loads(entry.value), slot, now):
            return True
    return False
