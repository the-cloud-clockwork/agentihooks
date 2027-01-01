"""Live check that the installed hub names no hive for a waiting expert without an account that has quota left, and one
hive of two for an expert with such an account, over a store in memory and made up accounts."""

from typing import Any, cast
from unittest.mock import patch

SLUG, HIVES = "probe", ("hive-a", "hive-b")


def _named(week_left: int) -> list[int]:
    """How many waiting experts the hub names each hive for, when the one account has that much of its week left."""
    from scripts.hive import launch, registry
    from scripts.hub.admission import Admission
    from scripts.swarm import capacity, expert_launch, expert_lineage, expert_mission, fresh_proof, lease, naming
    from scripts.swarm.profile_choice import DEFAULT_PROFILES
    from scripts.swarm.store import RedisStore, SwarmConfig

    store: Any = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig(SLUG, "/repo", 2, 2, max_agents=50))
    now = lease.now_ms(store)
    for hive in HIVES:
        registry.register(store.redis, hive, hive, ["/repo"])
        registry.beat(store.redis, hive, {"heartbeat_at": now, "max_agents": 8})
    master = naming.build("master", store.config(SLUG).code, 1)
    expert_lineage.start(store, SLUG, expert_mission.TEMPLATE, "/missions/probe.md", "high", master, now)
    account = capacity.Account(expert_launch.HARNESS, "probe", "OPEN", 0, None, week_left, 8)
    hosted = dict.fromkeys(HIVES, frozenset({DEFAULT_PROFILES[expert_launch.LANE]}))
    unread = cast(Any, None)
    hub: Any = Admission(store, unread, unread, lambda: now)
    try:
        with (
            patch.object(Admission, "_accounts", return_value=[account]),
            patch.object(launch, "hosted_profiles", return_value=hosted),
        ):
            return [len(experts) for experts in hub._expert_waiting().values()]
    finally:
        hub._readers.shutdown(wait=True)


def keeps_none() -> bool:
    return _named(0) == [] and _named(90) == [1]
