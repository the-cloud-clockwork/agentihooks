# ruleid: feature-hive-scheduler-orphan-wake-reap
def _unlink_wakes(state, keys, held):
    with state.redis.pipeline() as pipe:
        pipe.unlink(*keys)
        pipe.execute()


# ruleid: feature-hive-scheduler-orphan-wake-reap
def _unlink_wakes(state, keys, held):
    with state.redis.pipeline() as pipe:
        pipe.watch(state.watch_key, *keys)
        document = read_document(state)
        check(document, held)
        referenced = _wake_references(document)
        orphaned = [key for key in keys if key not in referenced]
        pipe.multi()
        pipe.unlink(*orphaned)
        pipe.execute()


# ok: feature-hive-scheduler-orphan-wake-reap
def _unlink_wakes(state, keys, held):
    with state.redis.pipeline() as pipe:
        pipe.watch(state.watch_key, *keys)
        document = read_document(state)
        check(document, held)
        referenced = _wake_references(document)
        orphaned = [
            key for key in keys if key not in referenced and pipe.type(key) in ("list", b"list") and pipe.ttl(key) == -1
        ]
        pipe.multi()
        pipe.unlink(*orphaned)
        pipe.execute()
