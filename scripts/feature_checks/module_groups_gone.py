"""Live check that the installed package holds none of the coordination modules deleted as failing groups, while a living
module of each folder they left is still there."""

from importlib.util import find_spec

DELETED = (
    "scripts.events.states",
    "scripts.tick.cpu_measure",
    "scripts.inbox.migration",
    "scripts.swarm.archive_migration",
    "scripts.swarm_v2.kubernetes.commands",
    "scripts.swarm_v2.worker.control",
    "scripts.swarm_v2.cache",
    "scripts.swarm_v2.garbage_collection",
    "scripts.swarm_v2.outcomes",
    "scripts.swarm_v2.worker_storage",
    "scripts.swarm_v2.worker.supervisor",
    "scripts.swarm_v2.case_results",
    "scripts.swarm_v2.import_sessions",
)
LIVING = (
    "scripts.events.factory",
    "scripts.tick.registry",
    "scripts.inbox.store",
    "scripts.swarm.fencing",
    "scripts.swarm_v2.runtime",
    "scripts.swarm_v2.kubernetes.terminal",
    "scripts.swarm_v2.worker.start",
)


def gone() -> bool:
    """Whether no deleted module can be found and every living neighbour can."""
    return not any(find_spec(name) for name in DELETED) and all(find_spec(name) for name in LIVING)
