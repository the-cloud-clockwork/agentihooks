"""Live check that an old stored host room holds no expert a hive has a place for, asked of the installed pass."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

STARTED = "started"
HOST_FULL = "the stored host room is 0"
HIVES_FULL = "no hive has room"


def _pass(refusal: str, slot: bool = True, **launcher: Any) -> list[str]:
    """The lines of one expert seats pass over a lineage with an empty seat, beside a stored host room of 0."""
    from scripts.swarm import expert_launch, expert_lineage, expert_seat, naming, seat_launch, seat_spawn

    name = naming.seat_label(expert_launch.LANE, 1)
    lineage = SimpleNamespace(id=name, seat=f"{name}@probe")
    runtime = SimpleNamespace(
        has_capacity=lambda config: slot, placement_refusal=lambda lane, task: refusal, **launcher
    )
    store = MagicMock()
    store.agents.return_value = []
    store.redis.lrange.return_value = []
    with (
        patch.object(expert_lineage, "closing", return_value=[]),
        patch.object(expert_lineage, "running", return_value=[lineage]),
        patch.object(expert_lineage, "launch_failures", return_value={}),
        patch.object(expert_lineage, "launch_waited"),
        patch.object(expert_seat, "_left", return_value=[]),
        patch.object(seat_launch, "reserved", return_value=set()),
        patch.object(seat_launch, "start", return_value=[STARTED]),
        patch.object(seat_spawn, "host_hold", return_value=HOST_FULL),
    ):
        return expert_seat.run("probe", SimpleNamespace(state="running"), store, runtime, 1)


def holds() -> bool:
    """Whether a free place on a hive starts the expert, while full hives, a missing session slot and, in a swarm
    without hives, the stored room still hold it."""
    hives = {"hive_launch": object()}
    unslotted = _pass("", slot=False, **hives)
    return (
        _pass("", **hives) == [STARTED]
        and _pass(HIVES_FULL, **hives) == [HIVES_FULL]
        and unslotted not in ([STARTED], [HOST_FULL])
        and _pass("") == [HOST_FULL]
    )
