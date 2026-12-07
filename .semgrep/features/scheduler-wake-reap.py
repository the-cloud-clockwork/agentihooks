def rechecked_ttl(redis, key):
    if redis.ttl(key) == -1:
        # ruleid: feature-scheduler-wake-reap-ttl-recheck
        redis.unlink(key)


def atomic_delete(redis, script, key):
    # ok: feature-scheduler-wake-reap-ttl-recheck
    redis.eval(script, 1, key)


def unbounded_scan(redis, prefix):
    # ruleid: feature-scheduler-wake-reap-bounded-scan
    return redis.scan_iter(match=prefix, count=1000)


def bounded_scan(redis, prefix, cursor):
    # ok: feature-scheduler-wake-reap-bounded-scan
    return redis.scan(cursor=cursor, match=prefix, count=1000)
