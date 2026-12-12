def snapshot(installed):
    # ruleid: feature-hive-compiled-inventory
    return sorted(installed.get("managed_mcp_servers", []))


def grade(home):
    # ruleid: feature-hive-compiled-inventory
    return _present(home / "rules", "rules")


def publish(redis, key, found):
    # ruleid: feature-hive-compiled-inventory
    redis.set(key, found, ex=TTL_SECONDS)


def snapshot(home, installed):
    # ok: feature-hive-compiled-inventory
    return config_inventory.mcp(home, installed)


def grade(home):
    # ok: feature-hive-compiled-inventory
    return binding.inspect(home, "engineer", "claude")


def publish(redis, key, found):
    expiry = REFRESH_SECONDS * 2 if unhealthy(found) else TTL_SECONDS
    # ok: feature-hive-compiled-inventory
    redis.set(key, found, ex=expiry)
