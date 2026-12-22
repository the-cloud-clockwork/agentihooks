"""Changes of one string key that hold only while it still has the value the caller read."""

from typing import Any

DROP = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0"
SWAP = "if (redis.call('GET', KEYS[1]) or '') ~= ARGV[1] then return 0 end redis.call('SET', KEYS[1], ARGV[2]) return 1"


def drop(client: Any, key: str, value: str) -> Any:
    """Delete key while it holds value; 1 when it went. On a pipeline the answer comes from execute."""
    from scripts.inbox.record_client import Script, step

    def body(redis: Any) -> int:
        return redis.delete(key) if redis.get(key) == value else 0

    return step(client, body, Script(DROP, (key,), (value,)))


def swap(client: Any, key: str, expected: str, value: str) -> bool:
    """Set key to value while it holds expected, an empty string for a missing key; whether it did."""
    from scripts.inbox.record_client import Script, step

    def body(redis: Any) -> int:
        if (redis.get(key) or "") != expected:
            return 0
        redis.set(key, value)
        return 1

    return bool(step(client, body, Script(SWAP, (key,), (expected, value))))
