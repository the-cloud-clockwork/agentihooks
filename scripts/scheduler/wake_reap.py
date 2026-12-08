from __future__ import annotations

import json
from collections import deque
from itertools import islice
from typing import TYPE_CHECKING, Any, cast

from scripts.events.bus import StateConflict
from scripts.scheduler.lease import Busy, Lease, dispatch_lock

if TYPE_CHECKING:
    from scripts.events.redis_state import RedisStateStore

BATCH_SIZE = 1000
INTERVAL_S = 3600
DRAIN_S = 30


def live_keys(entries: dict[str, Any], prefix: str) -> set[str]:
    keys = {prefix + entry_id for entry_id in entries}
    for entry in entries.values():
        try:
            payload = json.loads(entry["payload"])
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and isinstance(key := cast(dict[str, Any], payload).get("key"), str):
            keys.add(key)
    return keys


class WakeReaper:
    def __init__(self, state: RedisStateStore, name: str, prefix: str) -> None:
        self.state = state
        self.name = name
        self.prefix = prefix
        self.pending: deque[str | bytes] = deque()
        self.cursor = 0
        self.next_scan = 0.0
        self.next_batch = 0.0

    def run(self, now: float, held: Lease | None = None) -> None:
        if now < self.next_batch:
            return
        if not self.pending:
            if self.cursor == 0 and now < self.next_scan:
                return
            self.cursor, page = self.state.redis.scan(
                cursor=self.cursor, match=self.prefix + "*", count=BATCH_SIZE, _type="list"
            )
            self.pending.extend(page)
        batch = list(islice(self.pending, BATCH_SIZE))
        candidates = list[str]()
        for raw in batch:
            key = raw.decode() if isinstance(raw, bytes) else raw
            if key.startswith(self.prefix) and self.state.redis.ttl(key) == -1:
                candidates.append(key)
        if candidates:
            referenced = self._references()
            candidates = [key for key in candidates if key not in referenced]
            if candidates and not self._delete(candidates, held):
                return
        for _ in batch:
            self.pending.popleft()
        if batch:
            self.next_batch = now + DRAIN_S
        if not self.pending and self.cursor == 0:
            self.next_scan = now + INTERVAL_S

    def _references(self) -> set[str]:
        stored = self.state.get(self.name)
        document = json.loads(stored.value) if stored is not None else dict[str, Any]()
        return live_keys(document.get("entries", {}), self.prefix)

    def _delete(self, candidates: list[str], held: Lease | None) -> bool:
        from scripts.events.scheduler_state import unlink_wakes

        try:
            if held is not None:
                return unlink_wakes(self.state, candidates, held, self._references)
            with dispatch_lock(self.state, self.name) as lease:
                return unlink_wakes(self.state, candidates, lease, self._references)
        except (Busy, StateConflict):
            return False
