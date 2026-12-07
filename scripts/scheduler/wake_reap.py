import json
from collections.abc import Iterator
from itertools import islice
from typing import Any, cast

BATCH_SIZE = 1000
INTERVAL_S = 3600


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
    def __init__(self, redis: Any, prefix: str) -> None:
        self.redis = redis
        self.prefix = prefix
        self.pending: Iterator[str | bytes] | None = None
        self.next_scan = 0.0

    def run(self, entries: dict[str, Any], now: float) -> None:
        if self.pending is None:
            if now < self.next_scan:
                return
            self.pending = iter(self.redis.scan_iter(match=self.prefix + "*", count=BATCH_SIZE, _type="list"))
        candidates = list(islice(self.pending, BATCH_SIZE))
        live = live_keys(entries, self.prefix)
        for raw in candidates:
            key = raw.decode() if isinstance(raw, bytes) else raw
            if not key.startswith(self.prefix) or key in live:
                continue
            if self.redis.type(key) not in ("list", b"list") or self.redis.ttl(key) != -1:
                continue
            if self.redis.ttl(key) == -1:
                self.redis.unlink(key)
        if len(candidates) < BATCH_SIZE:
            self.pending = None
            self.next_scan = now + INTERVAL_S
