def _wake(redis, slug, herdr, agent, prompted):
    try:
        if host := reports.host(agent):
            if reports.Reports(redis).read(host) is None:
                # ruleid: feature-wake-outcomes-recorded
                return False
    except Exception:
        # ruleid: feature-wake-outcomes-recorded
        return False
    return True


def _hive_wake(redis, host, slug, agent):
    if redis.get(host) is None:
        # ruleid: feature-wake-outcomes-recorded
        return False
    orders.command(host, order)


def _wake(redis, slug, herdr, agent, prompted):
    try:
        if host := reports.host(agent):
            if reports.Reports(redis).read(host) is None:
                # ok: feature-wake-outcomes-recorded
                return f"hive {host} is not reporting"
    except Exception as exc:
        # ok: feature-wake-outcomes-recorded
        return f"herdr could not prompt {agent.name}: {exc}"
    # ok: feature-wake-outcomes-recorded
    return None
