import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

SLUG, NOW_MS = "probe", 1_800_000_000_000


def _retirement(front_live: bool) -> bool:
    from scripts.events import state
    from scripts.hive import scope
    from scripts.inbox import bus, record_bell
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
    from scripts.swarm_v2 import master_fill, master_scale, masters

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    front, second = masters.seats(SLUG, 2)
    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}),
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(master_fill, "run", return_value=[]),
        patch.object(master_scale, "_post_owed", return_value=[]),
    ):
        store.create(SwarmConfig(SLUG, "/repo", 1, 0))
        store.update(SLUG, state="running", masters_step=12)
        names: set[str] = set()
        for seat in (front, second) if front_live else (second,):
            name: str = store.next_name(SLUG, MASTER)
            store.start_execution(
                SLUG, AgentRecord(name, MASTER, seat.partition("@")[0], seat=seat, state="working")
            )
            store.seats.occupy(seat, name, 1)
            names.add(name)
        table = masters.MasterSeats(store.redis)
        store.redis.hset(table.key(SLUG), mapping={"count": 2})
        runtime = SimpleNamespace(live_names=lambda: names)
        doc: dict[str, Any] = {"phases": [], "tasks": []}
        for at in (NOW_MS, NOW_MS + master_scale.HOLD_MS):
            master_scale.run(SLUG, store.config(SLUG), store, runtime, doc, at)
        return any(f"seat {second} retires" in item.text for item in InboxStore(store.redis).pending_items(second))


def checked() -> bool:
    from scripts.swarm import fresh_checks

    return fresh_checks.master_count_lanes() and [_retirement(False), _retirement(True)] == [False, True]
