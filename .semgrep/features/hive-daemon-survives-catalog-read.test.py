# ruleid: feature-hive-daemon-survives-catalog-read
def publish_config(redis, local_id, repos):
    from scripts.hive import config

    config.publish(redis, local_id, repos)


# ruleid: feature-hive-daemon-survives-catalog-read
def publish_config(redis, local_id, repos):
    from scripts.hive import config

    try:
        config.publish(redis, local_id, repos)
    except openbao_kv.OpenBaoError as exc:
        print(exc)


# ok: feature-hive-daemon-survives-catalog-read
def publish_config(redis, local_id, repos):
    from scripts import openbao_kv
    from scripts.hive import config

    try:
        config.publish(redis, local_id, repos)
    except (openbao_kv.OpenBaoError, registry.HiveError) as exc:
        print(exc)
