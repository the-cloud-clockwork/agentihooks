from typing import Any


def rechecked_ttl(redis: Any, key: str) -> None:
    if redis.ttl(key) == -1:
        # ruleid: feature-scheduler-wake-reap-ttl-recheck
        redis.unlink(key)


def atomic_delete(redis: Any, script: str, key: str) -> Any:
    # ok: feature-scheduler-wake-reap-ttl-recheck
    redis.eval(script, 1, key)


def unbounded_scan(redis: Any, prefix: str) -> Any:
    # ruleid: feature-scheduler-wake-reap-bounded-scan
    return redis.scan_iter(match=prefix, count=1000)


def bounded_scan(redis: Any, prefix: str, cursor: int) -> Any:
    # ok: feature-scheduler-wake-reap-bounded-scan
    return redis.scan(cursor=cursor, match=prefix, count=1000)
