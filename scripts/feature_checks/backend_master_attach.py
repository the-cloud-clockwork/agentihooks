"""Live check that a backend master launch, by the tick's fill and by master up beside a live front door, takes the
handoff transfer of its seat and settles it when the launch fails, asked of the installed code over a stand in store."""

from contextlib import suppress
from typing import Any, cast
from unittest.mock import MagicMock, patch

SLUG, SEAT_NAME = "probe", "master-2"
SEAT = f"{SEAT_NAME}@{SLUG}"
ROW = {"id": "probe"}


def _unprimed(_store: Any, _slug: str, _seat: str, task: dict[str, Any]) -> dict[str, Any]:
    return task


def attached() -> bool:
    """Whether both launches ask for the transfer of their own seat, carry it on the task and settle it on failure."""
    from scripts.handoff import transfers
    from scripts.swarm import master_launch, seat_spawn, tick
    from scripts.swarm.store import MASTER, AgentRecord, SwarmError
    from scripts.swarm.tick import SpawnError
    from scripts.swarm_v2 import master_fill, master_seat_alarm, masters

    record = AgentRecord("probe-master", MASTER, SEAT_NAME, seat=SEAT)
    tasks: list[dict[str, Any]] = []

    def refused(*given: Any) -> None:
        tasks.append(given[-1](record))
        raise seat_spawn.SeatFailed(record, SpawnError("probe"))

    store, runtime, seats = cast(Any, MagicMock()), cast(Any, MagicMock()), cast(Any, MagicMock())
    store.handoff.return_value = ""
    store.redis.hget.return_value = None
    runtime.live_names.return_value = set[str]()
    seats.count.return_value = 2
    seats.retired.return_value = set[str]()
    with (
        patch.object(transfers, "attach", return_value=ROW) as attach,
        patch.object(transfers, "failed") as failed,
        patch.object(masters, "MasterSeats", return_value=seats),
        patch.object(seat_spawn, "place_seat", refused),
        patch.object(seat_spawn, "placed_elsewhere", return_value=""),
        patch.object(seat_spawn, "no_slot", return_value=""),
        patch.object(master_seat_alarm, "failed"),
        patch.object(master_launch, "_free_seat", return_value=2),
        patch.object(master_launch, "primed", _unprimed),
        patch.object(tick, "primed", _unprimed),
    ):
        master_fill.launch(SLUG, store.config(SLUG), store, runtime, SEAT_NAME, {"owns": [], "masters": 2}, 1)
        with suppress(SwarmError):
            cast(Any, master_launch)._beside(store, SLUG, runtime, 1, set[str]())
    asked = [call.kwargs.get("seat") for call in attach.call_args_list]
    carried = [task.get("transfer") for task in tasks]
    return asked == [SEAT, SEAT] and carried == [ROW, ROW] and failed.call_count == 2
