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
