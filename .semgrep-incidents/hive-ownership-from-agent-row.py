from typing import Any


def record_only(store: Any, member: str, slug: str, name: str) -> bool:
    # ruleid: hive-ownership-from-agent-row
    return any(agent.name == name and agent.hive == member for agent in store.agents(slug))


def record_in_a_branch(agent: Any, member: str) -> bool:
    # ruleid: hive-ownership-from-agent-row
    if agent.hive == member:
        return True
    return False


def placed(store: Any, placements: Any, member: str, slug: str, name: str) -> bool:
    # ok: hive-ownership-from-agent-row
    return any(
        agent.name == name and agent.hive == member and placements.holds(store, member, slug, name)
        for agent in store.agents(slug)
    )


def another_field(agent: Any, name: str) -> bool:
    # ok: hive-ownership-from-agent-row
    return agent.name == name
