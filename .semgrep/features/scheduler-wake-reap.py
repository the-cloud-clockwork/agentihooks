from functools import partial
from typing import Any


def rechecked_ttl(redis: Any, key: str) -> None:
    if redis.ttl(key) == -1:
        # ruleid: feature-scheduler-wake-reap-ttl-recheck
        redis.unlink(key)


def atomic_delete(redis: Any, script: str, key: str) -> Any:
    # ok: feature-scheduler-wake-reap-ttl-recheck
    redis.eval(script, 1, key)


def _unlink_persistent(key: str, commands: Any) -> int:
    # ok: feature-scheduler-wake-reap-ttl-recheck
    return commands.unlink(key) if commands.type(key) == "list" and commands.ttl(key) == -1 else 0


def guarded_outside_a_step(redis: Any, key: str) -> int:
    # ruleid: feature-scheduler-wake-reap-ttl-recheck
    return redis.unlink(key) if redis.type(key) == "list" and redis.ttl(key) == -1 else 0


def body_called_outside_a_step(redis: Any, key: str) -> int:
    # ruleid: feature-scheduler-wake-reap-ttl-recheck
    return _unlink_persistent(key, redis)


def body_in_a_step(step: Any, redis: Any, key: str, script: str) -> None:
    # ok: feature-scheduler-wake-reap-ttl-recheck
    step(redis, partial(_unlink_persistent, key), script)


def unbounded_scan(redis: Any, prefix: str) -> Any:
    # ruleid: feature-scheduler-wake-reap-bounded-scan
    return redis.scan_iter(match=prefix, count=1000)


def bounded_scan(redis: Any, prefix: str, cursor: int) -> Any:
    # ok: feature-scheduler-wake-reap-bounded-scan
    return redis.scan(cursor=cursor, match=prefix, count=1000)
