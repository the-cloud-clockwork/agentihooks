# ruleid: feature-master-fallback-spares-booting
def _critical(store, slug, state, now_ms, force):
    last = None
    if (last and now_ms - last["at"] < RETRY_MS) or _starting(store, slug, now_ms):
        return Change([])
    return _start_runner(slug, state, now_ms, force)


# ruleid: feature-master-fallback-spares-booting
def _critical(store, slug, state, now_ms, force, live):
    last = None
    if last and now_ms - last["at"] < RETRY_MS:
        return Change([])
    return _start_runner(slug, state, now_ms, force)


# ok: feature-master-fallback-spares-booting
def _critical(store, slug, state, now_ms, force, live):
    last = None
    if (last and now_ms - last["at"] < RETRY_MS) or _starting(store, slug, now_ms, live):
        return Change([])
    return _start_runner(slug, state, now_ms, force)


# ruleid: feature-master-fallback-launch-ceiling
def _ceiling_ms(agent, live):
    return master_start.deadline_ms(agent)


# ok: feature-master-fallback-launch-ceiling
def _ceiling_ms(agent, live):
    if agent.name in live and agent.state == "starting":
        return max(master_start.deadline_ms(agent), LAUNCH_CEILING_MS)
    return master_start.deadline_ms(agent)
