from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock


def read_each_pass() -> bool:
    """Whether the installed lane loop judges a kept spoke's offers by a lane harness changed since it was built."""
    from scripts.hive import lanes
    from scripts.swarm import offer_quota
    from scripts.swarm.store import SwarmConfig

    lane = {"agent": "codex"}

    def config(slug: str) -> SwarmConfig:
        return SwarmConfig(slug, "/repo", 1, 1, engine="events", lanes={"eng": dict(lane)})

    store = SimpleNamespace(slugs=lambda: ["probe"], config=config)
    bus, held, spokes = Mock(), dict[tuple[str, str], Any](), cast(Any, lanes).spokes
    [first] = spokes(store, bus, Mock(), "probe", ("eng",), held)
    before = offer_quota.permitted(first.config.swarm, "eng", {})
    lane["agent"] = "claude"
    [second] = spokes(store, bus, Mock(), "probe", ("eng",), held)
    after = offer_quota.permitted(second.config.swarm, "eng", {})
    return second is first and (before, after) == (("codex",), ("claude",))
