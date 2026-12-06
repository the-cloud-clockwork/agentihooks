import json
import time
from collections.abc import Iterator
from itertools import islice
from typing import Any

from scripts.events.bus import StateEntry, StateStore
from scripts.events.redis_state import RedisStateStore
from scripts.events.scheduler_state import scheduler_documents
from scripts.inbox.seats import is_seat  # pyright: ignore[reportUnknownVariableType]
from scripts.scheduler.core import Scheduler
from scripts.scheduler.lease import Busy, LostLock

SCAN_ROWS = 128
DISCOVERY_SECONDS = 30


def aimed(entry: dict[str, Any]) -> bool:
    slots = entry.get("slots", [])
    return bool(slots) and all(slot.get("kind") == "inbox" and is_seat(slot["address"]) for slot in slots)


class SeatDispatch:
    def __init__(self, state: StateStore) -> None:
        self.state = state
        self._sources: dict[tuple[str, str], Scheduler] = {}
        self._scan: Iterator[tuple[StateStore, StateEntry]] | None = None
        self._next_scan = 0.0

    def _discover(self) -> None:
        now = time.monotonic()
        if self._scan is None:
            if now < self._next_scan:
                return
            self._scan = scheduler_documents(self.state)
        batch = list(islice(self._scan, SCAN_ROWS))
        for state, stored in batch:
            assert isinstance(state, RedisStateStore)
            entries = json.loads(stored.value).get("entries", {}).values()
            key = (state.watch_key, stored.key)
            if any(aimed(entry) and entry["state"] in ("active", "pending") for entry in entries):
                self._sources[key] = Scheduler(state, namespace=stored.key.removesuffix(".entries"))
            else:
                self._sources.pop(key, None)
        if len(batch) < SCAN_ROWS:
            self._scan = None
            self._next_scan = now + DISCOVERY_SECONDS

    def run_due(self, *, now: float | None = None) -> int:
        self._discover()
        fired = 0
        for scheduler in self._sources.values():
            try:
                fired += scheduler.run_due(now=now, only_seats=True)
            except (Busy, LostLock):
                continue
        return fired
