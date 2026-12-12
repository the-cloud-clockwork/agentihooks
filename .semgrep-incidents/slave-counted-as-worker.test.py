def loaded_hives(agents: list) -> set:
    # ruleid: slave-counted-as-worker
    seated = {agent.execution_id for agent in agents if agent.lane == placement.MASTER}
    for agent in agents:
        # ruleid: slave-counted-as-worker
        if agent.lane != placement.MASTER:
            count(agent)
    return seated


def _full(agents: list) -> int:
    # ruleid: slave-counted-as-worker
    return sum(1 for agent in agents if agent.lane != MASTER)


def _local_worker(agent: object) -> bool:
    # ruleid: slave-counted-as-worker
    return agent.runtime_backend == LOCAL and agent.lane != MASTER


def is_master(name: str) -> bool:
    # ruleid: slave-counted-as-worker
    return name.startswith(("master@", "master-")) or is_title(name)


def is_master(name: str) -> bool:
    # ruleid: slave-counted-as-worker
    return name.startswith(("master@", "master-", "slave@")) or is_title(name)


def is_master(name: str) -> bool:
    # ruleid: slave-counted-as-worker
    return name.startswith(("master@", "master-", "slave-")) or is_title(name)


def loaded_hives(agents: list) -> set:
    # ok: slave-counted-as-worker
    seated = {agent.execution_id for agent in agents if agent.lane in (placement.MASTER, SLAVE)}
    for agent in agents:
        # ok: slave-counted-as-worker
        if agent.lane not in (placement.MASTER, SLAVE):
            count(agent)
    return seated


def _full(agents: list) -> int:
    # ok: slave-counted-as-worker
    return sum(1 for agent in agents if agent.lane not in (MASTER, SLAVE))


def _local_worker(agent: object) -> bool:
    # ok: slave-counted-as-worker
    return agent.runtime_backend == LOCAL and agent.lane not in (MASTER, SLAVE)


def is_master(name: str) -> bool:
    # ok: slave-counted-as-worker
    return name.startswith(("master@", "master-", "slave@", "slave-")) or is_title(name)


def loaded_hives(agents: list) -> set:
    # ruleid: slave-counted-as-worker
    seated = {agent.execution_id for agent in agents if agent.lane in (placement.MASTER,)}
    for agent in agents:
        # ruleid: slave-counted-as-worker
        if agent.lane not in (placement.MASTER,):
            count(agent)
    return seated


def _full(agents: list) -> int:
    # ruleid: slave-counted-as-worker
    return sum(1 for agent in agents if agent.lane not in (MASTER,))


def _local_worker(agent: object) -> bool:
    # ruleid: slave-counted-as-worker
    return agent.runtime_backend == LOCAL and agent.lane not in (MASTER,)


def task_lane(agent: object) -> bool:
    # ok: slave-counted-as-worker
    return agent.lane == MASTER
