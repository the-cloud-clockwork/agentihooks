def _worker_grant(member):
    # ruleid: feature-hive-master-key-grants
    return auth.writable_keys(member)


def _member_keys(client, member_id):
    # ruleid: feature-hive-master-key-grants
    hive = registry.show(client, member_id)
    return writable_keys(member_id, "master" not in hive["excluded"])


def swarm_record_publish(member, master=False):
    # ok: feature-hive-master-key-grants
    return auth.writable_keys(member, master)
