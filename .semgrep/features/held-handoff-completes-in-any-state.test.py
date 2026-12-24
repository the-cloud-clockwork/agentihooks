# ok: feature-held-handoff-completes-in-any-state
def _reap_agent(judging, agent):
    with agent_reads.live():
        agent = operator_grace.due(store, slug, agent, agent.name in live, now_ms)
    if agent.lane == tick.MASTER and agent.state == "starting":
        return []
    return _missing(judging, agent)


# ruleid: feature-held-handoff-completes-in-any-state
def _reap_admitted(judging, agent):
    if agent.state == "retiring":
        return []
    return _missing(judging, agent)


def judge(judging, agent):
    # ruleid: feature-held-handoff-completes-in-any-state
    if agent.lane == tick.MASTER and agent.state == "starting":
        return []
    with agent_reads.live():
        agent = operator_grace.due(store, slug, agent, agent.name in live, now_ms)
    return _missing(judging, agent)


def judge_bare(judging, agent):
    # ruleid: feature-held-handoff-completes-in-any-state
    if agent.state in {"awaiting-decision", "retiring"}:
        return []
    agent = operator_grace.due(store, slug, agent, agent.name in live, now_ms)
    return _missing(judging, agent)


def judge_lane(judging, agent):
    # ok: feature-held-handoff-completes-in-any-state
    if agent.lane != tick.MASTER:
        return []
    agent = operator_grace.due(store, slug, agent, agent.name in live, now_ms)
    return _missing(judging, agent)
