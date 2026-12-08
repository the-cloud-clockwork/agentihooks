def _set_user(client, member_id, password):
    # ruleid: feature-hive-master-key-grants
    keys = _acl_keys(member_id)
    redis_acl.set_user(client, f"hive-{member_id}", _digest(password), ACL_CATEGORIES, keys, ACL_PATTERNS)


def _member_keys(client, member_id):
    # ruleid: feature-hive-master-key-grants
    hive = registry.show(client, member_id)
    return _acl_keys(member_id, "master" not in hive["excluded"])


def regrant(redis):
    capable = masters(redis)
    for member_id in hive_state.index(redis):
        # ok: feature-hive-master-key-grants
        keys = _acl_keys(member_id, member_id in capable)
        redis_acl.regrant(redis, f"hive-{member_id}", ACL_CATEGORIES, keys, ACL_PATTERNS)
