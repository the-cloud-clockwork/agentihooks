"""Live check that the installed hub starts an agent of one swarm while the agent list of another, which has an expert
waiting, cannot be read, over a store in memory."""

import io
from contextlib import redirect_stderr
from typing import Any, cast
from unittest.mock import patch

HEALTHY, BROKEN, HIVE = "healthy-probe", "broken-probe", "hive-a"


def starts() -> bool:
    """Whether the hive has room, the look for waiting experts answers and the swarm holds the start back for none."""
    from scripts.hive import registry
    from scripts.hub.admission import Admission
    from scripts.seat_priority import Request
    from scripts.swarm import agent_lists, expert_lineage, expert_mission, fresh_proof, lease, naming
    from scripts.swarm.store import RedisStore, SwarmConfig

    store: Any = RedisStore(fresh_proof.memory_client())
    now = lease.now_ms(store)
    for slug in (HEALTHY, BROKEN):
        store.create(SwarmConfig(slug, "/repo", 2, 2, max_agents=4))
    registry.register(store.redis, HIVE, HIVE, ["/repo"])
    registry.beat(store.redis, HIVE, {"heartbeat_at": now, "max_agents": 8})
    store.redis.set(f"{registry.key(HIVE)}:sessions", "{}")
    master = naming.build("master", store.config(BROKEN).code, 1)
    expert_lineage.start(store, BROKEN, expert_mission.TEMPLATE, "/missions/probe.md", "high", master, now)
    store.redis.hset(store.key(BROKEN, "agents"), "torn", "{")
    unread = cast(Any, None)
    hub: Any = Admission(store, unread, unread, lambda: now)
    request = Request(f"{HEALTHY}/task", "eng")
    try:
        with (
            patch.dict(agent_lists.__dict__, {"_KEPT": {}, "_SAID": {}}),
            patch.object(Admission, "_accounts", return_value=[]),
            redirect_stderr(io.StringIO()),
        ):
            full = hub._full(HIVE, 0, request)
            try:
                held = hub._swarm_priority(HEALTHY, request, hub._waiting_priority(HEALTHY), "task")
            except agent_lists.BROKEN:
                return False
    finally:
        hub._readers.shutdown(wait=True)
    return not full and not held
