MASTER = "master"
SLAVE = "slave"


class AgentLike:
    lane: str


def _bad_counts_slave_literal(agent: AgentLike) -> bool:
    # ruleid: feature-slave-never-counted-as-master
    return agent.lane == "slave"


def _bad_counts_slave_constant(agent: AgentLike) -> bool:
    # ruleid: feature-slave-never-counted-as-master
    return agent.lane == SLAVE


def held_filter(agent: AgentLike) -> bool:
    # ok: feature-slave-never-counted-as-master
    return agent.lane == MASTER
