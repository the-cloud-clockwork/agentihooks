"""Live check that a hive with no agent slot left takes no work offer, asked of the installed lane spoke on a made up
hive with one agent."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch


def _opens_the_queue(cap: int, marked_ms_ago: int | None = None, waiting: bool = False, room: int = 1) -> bool:
    """Whether the hive's spoke asks the lane queue for an offer at that max agents, with the hub's mark of a room kept
    for an expert that old, if any, and with an expert lineage that waits or none."""
    from scripts.hive import admission, headroom, lanes, registry
    from scripts.hive.spoke import Spoke, SpokeConfig
    from scripts.swarm import capacity, expert_lineage, fresh_proof
    from scripts.swarm.store import RedisStore

    bus: Any = Mock()
    bus.for_swarm.return_value = bus
    bus.state.return_value.get.return_value = None
    bus.queue.return_value.take.return_value = None
    agent = SimpleNamespace(name="eng-1", lane="eng", state="working", hive="probe", task="")

    def bare_config(_slug: str) -> SimpleNamespace:
        return SimpleNamespace()

    lab = cast(Any, fresh_proof)
    redis = lab._lab_client(lab._LabRecords())
    store = SimpleNamespace(
        redis=redis,
        key=RedisStore(redis).key,
        slugs=lambda: ["probe"],
        agents=Mock(return_value=[agent]),
        config=bare_config,
    )
    account = capacity.Account("claude", "probe", "OPEN", 0, None, 90, 3)
    config = SpokeConfig(
        cast(Any, SimpleNamespace(slug="probe")),
        "eng",
        "probe",
        accounts=lambda *_args, **_kwargs: [account],
        slots_left=lanes.HiveCount(store, "probe").left,
    )
    reading = {
        "cpus": 32,
        "load5": 0,
        "total_mb": 32_000,
        "available_mb": (100 - admission.HOST_PERCENT) * 320 + room * admission.AGENT_MB,
    }
    record: dict[str, Any] = {"max_agents": cap, "excluded": []}
    if marked_ms_ago is not None:
        record["expert_room"] = {"count": 1, "at": registry.wall_ms() - marked_ms_ago}
    lineages = [SimpleNamespace(id="expert-1")] if waiting else []
    with (
        patch.object(registry, "show", return_value=record),
        patch.object(headroom, "read", return_value=reading),
        patch.object(expert_lineage, "running", return_value=lineages),
    ):
        Spoke(config, bus, Mock(), Mock(), lambda: reading, view=cast(Any, lambda: None)).poll()
    return bool(bus.queue.called)


def left_to_others() -> bool:
    """Whether a hive at its max agents and one with max agents zero ask for no offer, and one below asks."""
    return [_opens_the_queue(cap) for cap in (0, 1, 2)] == [False, False, True]


def expert_room_left() -> bool:
    return [_opens_the_queue(48, *mark) for mark in ((0, True), (120_000, True), (0, False))] == [
        False,
        True,
        True,
    ] and _opens_the_queue(48, 0, True, room=2)
