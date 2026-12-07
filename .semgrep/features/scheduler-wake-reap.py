def stale_ttl(redis, key):
    if redis.ttl(key) != -1:
        return
    prepare_batch()
    # ruleid: feature-scheduler-wake-reap-ttl-recheck
    redis.unlink(key)


def rechecked_ttl(redis, key):
    prepare_batch()
    if redis.ttl(key) == -1:
        # ok: feature-scheduler-wake-reap-ttl-recheck
        redis.unlink(key)
