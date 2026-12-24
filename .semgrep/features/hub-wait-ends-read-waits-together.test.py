def red(store: Any, slug: str, agents: list[AgentRecord]) -> None:
    for agent in agents:
        # ruleid: hub-wait-ends-read-waits-together
        idle.wait(store.redis, slug, agent.name)


def clean(store: Any, slug: str, agents: list[AgentRecord]) -> None:
    # ok: hub-wait-ends-read-waits-together
    idle.waits(store.redis, slug, [agent.name for agent in agents])
