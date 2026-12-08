# ruleid: feature-hive-catalog-failure-recorded
def publish_config(redis, local_id, repos):
    try:
        config.publish(redis, local_id, repos)
    except (openbao_kv.OpenBaoError, registry.HiveError) as exc:
        print(exc)


# ruleid: feature-hive-catalog-failure-recorded
def publish_config(redis, local_id, repos):
    try:
        config.publish(redis, local_id, repos)
    except (openbao_kv.OpenBaoError, registry.HiveError) as exc:
        CONFIG_READS[local_id] = exc


# ok: feature-hive-catalog-failure-recorded
def publish_config(redis, local_id, repos):
    try:
        config.publish(redis, local_id, repos)
        CONFIG_READS[local_id] = None
    except (openbao_kv.OpenBaoError, registry.HiveError) as exc:
        CONFIG_READS[local_id] = exc
        print(exc)


# ruleid: feature-hive-catalog-failure-recorded
def run(connect):
    writes = WriteFailures()
    while True:
        try:
            redis, waiter = connect()
            while True:
                writes.step("beat", lambda: beat(redis, local_id))
                writes.publish(redis, local_id)
        finally:
            stop.set()


# ok: feature-hive-catalog-failure-recorded
def run(connect):
    writes = WriteFailures()
    while True:
        try:
            redis, waiter = connect()
            while True:
                writes.step("beat", lambda: beat(redis, local_id))
                if local_id in CONFIG_READS:
                    writes.settle("config", CONFIG_READS.pop(local_id))
                writes.publish(redis, local_id)
        finally:
            stop.set()
