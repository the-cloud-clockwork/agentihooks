def quota(slug, agent, held):
    if not door(slug, agent, held):
        return ""
    # ruleid: feature-home-master-quota
    return agent.account or API


def quota(slug, agent, held):
    if not door(slug, agent, held):
        return ""
    # ok: feature-home-master-quota
    return (agent.account or CLAUDE_AI_LOGIN) if landed(agent) == CLAUDE_AI_LOGIN else API
