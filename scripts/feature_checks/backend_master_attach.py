"""Live check that a backend master launch, by the tick's fill and by master up beside a live front door, takes the
handoff transfer of its seat and settles it when the launch fails, and that a master or slave launch whose store went
silent keeps its record while its session may run, asked of the installed code over a stand in store."""

import json
from collections.abc import Callable
from contextlib import suppress
from typing import Any, cast
from unittest.mock import MagicMock, patch

SLUG, SEAT_NAME = "probe", "master-2"
SEAT = f"{SEAT_NAME}@{SLUG}"
ROW = {"id": "probe"}


def _unprimed(_store: Any, _slug: str, _seat: str, task: dict[str, Any]) -> dict[str, Any]:
    return task


def attached() -> bool:
    """Whether both launches ask for the transfer of their own seat, carry it on the task and settle it on failure, and
    no master or slave launch the store went silent on is dropped while its session may run."""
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
    settled = asked == [SEAT, SEAT] and carried == [ROW, ROW] and failed.call_count == 2
    return settled and _silent_launch_kept()


def _silent_launch_kept() -> bool:
    """Whether the front door by the tick and by master up, a backend master and a slave each keep a launch that
    reached another hive before the store went silent while that hive's last report is older than the failure, and
    drop it once a later report leaves it out."""
    from scripts.handoff import transfers
    from scripts.hive import reports
    from scripts.storage.errors import StoreSilent
    from scripts.swarm import affinity, capacity, lease, master_launch, master_start, seat_spawn, tick
    from scripts.swarm.store import MASTER, AgentRecord, SwarmError
    from scripts.swarm_v2 import master_fill, slave_seats
    from scripts.tick.steps import masters

    failed_at, hive = 2, "probe-elsewhere"
    record = AgentRecord("probe-master", MASTER, SEAT_NAME, seat=SEAT, hive=hive)

    def front_door(store: Any, runtime: Any) -> None:
        try:
            cast(Any, seat_spawn).place(SLUG, store.config(SLUG), store, runtime, MASTER, 1, MagicMock())
        except seat_spawn.SeatFailed as failure:
            cast(Any, masters)._launch_failed(SLUG, store, runtime, failure, True, {}, 1)

    launches: list[Callable[[Any, Any], Any]] = [
        front_door,
        lambda store, runtime: cast(Any, master_launch)._new(store, SLUG, runtime, 1, False),
        lambda store, runtime: master_fill.place(SLUG, store.config(SLUG), store, runtime, SEAT_NAME, 1, MagicMock()),
        lambda store, runtime: cast(Any, slave_seats)._place(
            SLUG, store.config(SLUG), store, runtime, "slave", record, 1
        ),
    ]

    def spawned_and_dropped(launch: Callable[[Any, Any], Any], reported_at: int) -> tuple[bool, bool]:
        store, runtime = cast(Any, MagicMock()), cast(Any, MagicMock())
        report = json.dumps({"names": ["probe-other"], "observed_at": reported_at})
        store.redis.get.side_effect = {reports.key(hive): report}.get
        store.next_name.return_value = record.name
        store.agents.return_value = [record]
        runtime.live_names.return_value = set[str]()
        runtime.spawn.side_effect = StoreSilent("probe")
        with suppress(seat_spawn.SeatFailed, SwarmError):
            launch(store, runtime)
        return runtime.spawn.called, store.drop_agent.called

    with (
        patch.object(transfers, "attach"),
        patch.object(transfers, "failed"),
        patch.object(affinity, "handed_off"),
        patch.object(affinity, "failed"),
        patch.object(capacity, "feed_spent"),
        patch.object(lease, "now_ms", return_value=failed_at),
        patch.object(master_launch, "primed"),
        patch.object(master_launch, "_filled", return_value={}),
        patch.object(master_start, "read", return_value={}),
        patch.object(master_start, "begin"),
        patch.object(master_start, "failed", return_value=[]),
        patch.object(tick, "primed"),
        patch.object(tick, "_release_hive_launch"),
        patch.object(slave_seats, "_launch_assignment"),
        patch.object(slave_seats, "_record_failure"),
    ):
        return all(
            [spawned_and_dropped(launch, failed_at - 1), spawned_and_dropped(launch, failed_at + 1)]
            == [(True, False), (True, True)]
            for launch in launches
        )
