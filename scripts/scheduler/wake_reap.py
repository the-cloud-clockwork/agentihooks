from __future__ import annotations

import json
from collections import deque
from itertools import islice
from typing import TYPE_CHECKING, Any, cast

from scripts.events.bus import StateConflict
from scripts.scheduler.lease import Busy, Lease, dispatch_lock, verify_lease

if TYPE_CHECKING:
    from scripts.events.redis_state import RedisStateStore

BATCH_SIZE = 1000
INTERVAL_S = 3600
UNLINK_PERSISTENT = """
if redis.call("TYPE", KEYS[1]).ok ~= "list" or redis.call("TTL", KEYS[1]) ~= -1 then
    return 0
end
return redis.call("UNLINK", KEYS[1])
"""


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

    def run(self, now: float, held: Lease | None = None) -> None:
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
        if not self.pending and self.cursor == 0:
            self.next_scan = now + INTERVAL_S

    def _references(self) -> set[str]:
        stored = self.state.get(self.name)
        document = json.loads(stored.value) if stored is not None else dict[str, Any]()
        return live_keys(document.get("entries", {}), self.prefix)

    def _delete(self, candidates: list[str], held: Lease | None) -> bool:
        try:
            if held is not None:
                return self._unlink(candidates, held)
            with dispatch_lock(self.state, self.name) as lease:
                return self._unlink(candidates, lease)
        except (Busy, StateConflict):
            return False

    def _unlink(self, candidates: list[str], held: Lease) -> bool:
        from redis.exceptions import WatchError

        from scripts.events.redis_state import WRITE_TRIES

        for _ in range(WRITE_TRIES):
            with self.state.redis.pipeline() as pipe:
                try:
                    pipe.watch(self.state.watch_key, *candidates)
                    verify_lease(self.state, held)
                    referenced = self._references()
                    orphaned = [key for key in candidates if key not in referenced]
                    if not orphaned:
                        return True
                    pipe.multi()
                    for key in orphaned:
                        pipe.eval(UNLINK_PERSISTENT, 1, key)
                    verify_lease(self.state, held)
                    pipe.execute()
                    return True
                except WatchError:
                    continue
        return False
