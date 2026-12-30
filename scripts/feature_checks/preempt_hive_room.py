"""Live check that the installed hub pass asks the lowest ranked agent on a full hive to hand off for an urgent task of a
lane below its cap, and asks nobody while another hive has room, over a store in memory."""

import contextlib
import io
import json
import os
import time
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

SLUG, FULL, SPARE = "probe", "full", "spare"
CALM = {"cpus": 64, "load5": 0.0, "available_mb": 90_000, "total_mb": 100_000, "pending": 0}


def _asked(**rooms: int) -> list[tuple[str, int, int]]:
    """The task each asked agent gives up, with the agents and the cap of the waiting task's lane the hub logs, after
    two passes over live hives with that many places. Two engineers sit on the full hive, an urgent ci task waits."""
    from scripts.events import state
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus
    from scripts.hive import both_stores, headroom, registry, scope
    from scripts.hive.orders import DONE, Ack, CommandOrder, Orders
    from scripts.hub import preemption
    from scripts.inbox import bus, record_bell
    from scripts.swarm import engine_migration, fresh_proof
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    rows: dict[str, dict[str, Any]] = {
        "ranked": {"id": "ranked", "lane": "eng", "rank": "high", "state": "claimed"},
        "lower": {"id": "lower", "lane": "eng", "state": "claimed"},
        "waiting": {"id": "waiting", "lane": "ci", "rank": "urgent", "state": "open", "claimed_by": ""},
    }
    ledger = Mock()
    ledger.metadata.return_value = {"_meta": {"rev": 1}}
    ledger.state.return_value = {"tasks": list(rows.values()), "phases": [], "freezes": []}
    now, shown = int(time.time() * 1000), io.StringIO()

    def work_answer(orders: Orders, hive: str, order: CommandOrder) -> Ack:
        return Ack(
            DONE,
            {},
            work_state={
                "execution_id": order.execution_id,
                "generation": order.generation,
                "observed_at": now,
                "known": True,
                "dirty": False,
                "unpushed": False,
            },
        )

    with (
        TemporaryDirectory() as folder,
        contextlib.closing(open_bus(BusConfig(backend="memory"))) as events,
        patch.object(preemption.factory, "open_bus", return_value=Mock(state=events.state)),
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}),
        patch.object(state, "backend", return_value="redis"),
        patch.object(both_stores, "buckets", return_value=frozenset()),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(Orders, "command", work_answer),
        patch.object(engine_migration, "repo_origin", return_value=""),
        contextlib.redirect_stderr(shown),
    ):
        store.create(SwarmConfig(SLUG, "/probe", max_eng=4, max_ci=2, engine="events"))
        for number, task in enumerate(("ranked", "lower"), 1):
            name = store.next_name(SLUG, "eng", now)
            seat = f"eng-{number}@{SLUG}"
            store.start_execution(SLUG, AgentRecord(name, "eng", task, harness="claude", hive=FULL, seat=seat))
            store.claim(SLUG, task, name, 600_000)
            rows[task]["claimed_by"] = name
        for hive, room in rooms.items():
            registry.register(store.redis, hive, hive, ["/probe"])
            registry.beat(store.redis, hive, {"heartbeat_at": now, "max_agents": room})
            store.redis.set(headroom.key(hive), json.dumps({**CALM, "measured_at": now}))
        for at in (now - preemption.INTERVAL_MS, now):
            preemption.Preemption(store, ledger, clock=lambda at=at: at).poll()
    found: list[tuple[str, int, int]] = []
    for line in shown.getvalue().splitlines():
        if " decision=" not in line:
            raise ValueError(f"unexpected hub output: {shown.getvalue()}")
        action, decision = line.split(" decision=", 1)
        lane = json.loads(decision)["lanes"]["ci"]
        found.append((action.split(" to hand off task ")[1].split()[0], lane["held"], lane["cap"]))
    return found


def asks() -> bool:
    return _asked(**{FULL: 2}) == [("lower", 0, 2)] and _asked(**{FULL: 2, SPARE: 5}) == []
