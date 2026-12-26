"""Live check that a hive with no agent slot left takes no work offer, asked of the installed lane spoke on a made up
hive with one agent."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch


def _opens_the_queue(cap: int) -> bool:
    """Whether the hive's spoke asks the lane queue for an offer at that max agents."""
    from scripts.hive import lanes, registry
    from scripts.hive.spoke import Spoke, SpokeConfig
    from scripts.swarm import capacity, expert_lineage

    bus: Any = Mock()
    bus.for_swarm.return_value = bus
    bus.state.return_value.get.return_value = None
    bus.queue.return_value.take.return_value = None
    agent = SimpleNamespace(name="eng-1", lane="eng", state="working", hive="probe", task="")
    store = SimpleNamespace(redis=object(), slugs=lambda: ["probe"], agents=Mock(return_value=[agent]))
    account = capacity.Account("claude", "probe", "OPEN", 0, None, 90, 3)
    config = SpokeConfig(
        cast(Any, SimpleNamespace(slug="probe")),
        "eng",
        "probe",
        accounts=lambda *_args, **_kwargs: [account],
        slots_left=lanes.HiveCount(store, "probe").left,
    )
    reading = {"cpus": 32, "load5": 0, "available_mb": 60_000}
    with (
        patch.object(registry, "show", return_value={"max_agents": cap, "excluded": []}),
        patch.object(expert_lineage, "running", return_value=[]),
    ):
        Spoke(config, bus, Mock(), Mock(), lambda: reading, view=cast(Any, lambda: None)).poll()
    return bool(bus.queue.called)


def left_to_others() -> bool:
    """Whether a hive at its max agents and one with max agents zero ask for no offer, and one below asks."""
    return [_opens_the_queue(cap) for cap in (0, 1, 2)] == [False, False, True]
