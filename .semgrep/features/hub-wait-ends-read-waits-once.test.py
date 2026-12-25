def one_by_one(store: Any, slug: str, agents: list[AgentRecord]) -> list[Any]:
    # ruleid: hub-wait-ends-read-waits-once
    return [idle.wait(store.redis, slug, agent.name) for agent in agents]


def batched(store: Any, slug: str, agents: list[AgentRecord]) -> dict[str, Any]:
    # ok: hub-wait-ends-read-waits-once
    return idle.waits(store.redis, slug, [agent.name for agent in agents])
