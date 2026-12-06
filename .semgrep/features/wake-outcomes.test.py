def _try_wake(redis, slug, herdr, agent):
    try:
        if host := reports.host(agent):
            if reports.Reports(redis).read(host) is None:
                # ruleid: feature-wake-outcomes-recorded
                return False
    except Exception:
        # ruleid: feature-wake-outcomes-recorded
        return None
    return None


# ruleid: feature-wake-outcomes-recorded
def _hive_wake(redis, host, slug, agent):
    order = CommandOrder(order_id, "nudge", slug, agent.name, agent.execution_id, agent.generation, WAKE_TEXT)
    Orders(redis).command(host, order)


def _try_wake(redis, slug, herdr, agent):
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


# ok: feature-wake-outcomes-recorded
def _hive_wake(redis, host, slug, agent):
    last = redis.get(key) or ""
    if last.startswith(prefix):
        ack = orders.command_ack(host, last)
        if ack is None:
            return f"hive {host} has not answered the last wake order"
    orders.command(host, order)
    return None
