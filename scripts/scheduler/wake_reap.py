import json
from collections import deque
from typing import Any, cast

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
    def __init__(self, redis: Any, prefix: str) -> None:
        self.redis = redis
        self.prefix = prefix
        self.pending: deque[str | bytes] = deque()
        self.cursor = 0
        self.next_scan = 0.0

    def run(self, entries: dict[str, Any], now: float) -> None:
        if not self.pending:
            if self.cursor == 0 and now < self.next_scan:
                return
            self.cursor, page = self.redis.scan(
                cursor=self.cursor, match=self.prefix + "*", count=BATCH_SIZE, _type="list"
            )
            self.pending.extend(page)
        live = live_keys(entries, self.prefix)
        for _ in range(min(BATCH_SIZE, len(self.pending))):
            raw = self.pending.popleft()
            key = raw.decode() if isinstance(raw, bytes) else raw
            if not key.startswith(self.prefix) or key in live or self.redis.ttl(key) != -1:
                continue
            self.redis.eval(UNLINK_PERSISTENT, 1, key)
        if not self.pending and self.cursor == 0:
            self.next_scan = now + INTERVAL_S
