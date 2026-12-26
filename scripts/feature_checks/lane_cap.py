"""Live check that the installed hub claim and hive spoke start no agent of a lane at its cap."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

SLUG = "probe"
CLAIMED = object()


def holds() -> bool:
    """Whether an offer of a lane at its cap, one agent still starting on another hive, is held with a wait before the
    claim and left in the queue by a spoke, while the offer of a lane with a place is claimed and taken."""
    from scripts.hive import admission as hive_admission
    from scripts.hive import lanes
    from scripts.hub.admission import Admission
    from scripts.swarm.store import AgentRecord, SwarmConfig

    config = SwarmConfig(SLUG, "/repo", 1, 2, max_agents=0, scaling="manual")
    agents = [
        AgentRecord("one", "ci", "a", hive="hive-a"),
        AgentRecord("two", "ci", "b", hive="hive-b", state="starting"),
    ]
    redis = Mock(get=Mock(return_value=None), smembers=Mock(return_value=set()), lrange=Mock(return_value=[]))
    store = SimpleNamespace(
        redis=redis,
        key=lambda *parts: ":".join(parts),
        slugs=lambda: [SLUG],
        config=lambda _slug: config,
        agents=lambda _slug: agents,
    )
    unread = cast(Any, SimpleNamespace())
    hub = cast(Any, Admission(cast(Any, store), unread, unread, lambda: 1))
    swarm = SimpleNamespace(full=lambda: "")

    def claim(lane: str) -> Any:
        with patch.object(Admission, "_recorded", return_value=CLAIMED):
            return hub._taken(SLUG, {"lane": lane, "task": "t", "hive": "hive-a"}, 1, swarm, None, [])

    held = claim("ci")
    if not isinstance(held, dict) or claim("eng") is not CLAIMED:
        return False
    count = lanes.HiveCount(store, "hive-a")
    waits = held.get(hive_admission.HELD) == "2 of 2 ci agents" and bool(held.get(hive_admission.WAIT_MS))
    return waits and bool(count.places(SLUG, "ci").refusal()) and not count.places(SLUG, "eng").refusal()
