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
        verify_lease(state, held)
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
        verify_lease(state, held)
        referenced = _wake_references(document)
        orphaned = [key for key in _persistent_wakes(state, keys) if key not in referenced]
        pipe.multi()
        pipe.unlink(*orphaned)
        pipe.execute()


# ruleid: feature-hive-scheduler-orphan-wake-reap
def _persistent_wakes(state, keys):
    return keys


# ok: feature-hive-scheduler-orphan-wake-reap
def _persistent_wakes(state, keys):
    facts = read_facts(state, keys)
    return [key for key, kind, ttl in facts if kind in ("list", b"list") and ttl == -1]
