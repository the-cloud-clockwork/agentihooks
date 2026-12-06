# ok: feature-master-fallback-spares-booting
def _deadline_ms(agent, live):
    deadline = master_start.deadline_ms(agent)
    if agent.name in live and agent.state == "starting":
        return max(deadline, LAUNCH_CEILING_MS)
    return deadline


# ruleid: feature-master-fallback-spares-booting
def _deadline_ms(agent, live):
    return master_start.deadline_ms(agent)


# ruleid: feature-master-fallback-spares-booting
def _deadline_ms(agent, live):
    deadline = master_start.deadline_ms(agent)
    if agent.state == "starting":
        return max(deadline, LAUNCH_CEILING_MS)
    return deadline


# ruleid: feature-master-fallback-spares-booting
def _deadline_ms(agent, live):
    deadline = master_start.deadline_ms(agent)
    if agent.name in live and agent.state == "starting":
        return deadline
    return deadline


# ok: feature-master-fallback-spares-booting-guard
def _critical(store, slug, state, now_ms, live: set[str], force):
    attempts = state.setdefault("attempts", [])
    last = attempts[-1] if attempts else None
    if (last and now_ms - last["at"] < RETRY_MS) or _starting(store, slug, now_ms, live):
        return Change([])
    return Change(["forced"])


# ruleid: feature-master-fallback-spares-booting-guard
def _critical(store, slug, state, now_ms, live: set[str], force):
    attempts = state.setdefault("attempts", [])
    last = attempts[-1] if attempts else None
    if (last and now_ms - last["at"] < RETRY_MS) or _starting(store, slug, now_ms, set()):
        return Change([])
    return Change(["forced"])


# ok: feature-master-fallback-spares-booting-guard
def _starting(store, slug, now_ms, live: set[str]):
    return any(
        agent.lane == MASTER and now_ms - agent.started_at < _deadline_ms(agent, live) for agent in store.agents(slug)
    )


# ruleid: feature-master-fallback-spares-booting-guard
def _starting(store, slug, now_ms, live: set[str]):
    return any(
        agent.lane == MASTER and now_ms - agent.started_at < master_start.deadline_ms(agent)
        for agent in store.agents(slug)
    )
