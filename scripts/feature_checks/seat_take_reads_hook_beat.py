import json
import os
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from scripts.hive import scope
from scripts.inbox.seats import seat_address
from scripts.swarm import idle, master_move, tick, tick_master
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import masters

SLUG = "probe"
NOW = 1_800_000_000_000
PATHS = ("supersede", "respawn_front", "finish_dead")


@dataclass(frozen=True)
class Played:
    kept: bool
    actions: list[str]


def play(path: str, age: int | None, state: str = "suspect", hive: str = "", reported: bool = False) -> Played:
    from scripts.swarm import fresh_proof

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    config = SwarmConfig(SLUG, "/repo", 1, 0)
    store.create(config)
    name = store.next_name(SLUG, MASTER)
    seat = seat_address(SLUG, MASTER)
    agent = store.start_execution(
        SLUG, AgentRecord(name, MASTER, MASTER, seat=seat, hive=hive, state=state, started_at=1, launched_at=1)
    )
    store.seats.occupy(seat, name, 1)
    generation = store.seats.occupant(seat).generation
    if age is not None:
        key = idle.key(SLUG, "heartbeat", name, f"{scope.root(hive)}:swarm")
        store.redis.set(key, json.dumps({"state": idle.WORKING, "at": NOW - age}))

    def drop(gone: str) -> None:
        store.drop_agent(SLUG, gone)

    def bindings(agents: list[AgentRecord]) -> dict[str, dict[str, bool]]:
        return {name: {"process": False}} if reported else {}

    runtime = SimpleNamespace(live_names=lambda: {name} if reported else set[str](), bindings=bindings)
    with patch.dict(os.environ, {"AGENTIHOOKS_MASTER_FALLBACK_MINUTES": "2"}):
        if path == "supersede":
            actions = master_move.supersede(store, SLUG, set(), NOW)
            changed = bool(actions)
        elif path == "respawn_front":
            with (
                patch.object(masters.stand_in, "refusal", return_value=""),
                patch.object(tick, "_recover_master", return_value=[]) as adopt,
                patch.object(tick, "_master", return_value=["launched"]) as launch,
            ):
                actions = cast(Any, masters)._respawn_front(SLUG, config, store, runtime, NOW, drop)
            changed = adopt.called or launch.called
        elif path == "verify":
            from scripts.hub import reconciler
            from scripts.tick.steps import observe

            with (
                scope.one_pass(),
                patch.object(reconciler, "hub_started", return_value=frozenset()),
                patch.object(tick, "_retire_or_stop", return_value=True) as retire,
                patch.object(tick, "_stop_hive", return_value="") as stop,
                patch.object(tick, "_drop", return_value=""),
            ):
                actions = cast(Any, observe)._verify(SLUG, store, SimpleNamespace(), runtime, {}, NOW)
            changed = retire.called or stop.called
        else:
            actions = cast(Any, tick_master)._finish_dead(store, SLUG, runtime, NOW)
            changed = bool(actions)
    current = next((record for record in store.agents(SLUG) if record.name == agent.name), None)
    occupant = store.seats.occupant(seat)
    kept = (
        current is not None
        and current.state == state
        and not master_move.superseded(store, SLUG, name)
        and occupant.occupant == name
        and occupant.generation == generation
        and not changed
    )
    return Played(kept, actions)


def check() -> bool:
    return (
        all(
            play(path, 1).kept
            and play(path, 119_999, hive="home").kept
            and not play(path, 120_000).kept
            and not play(path, None).kept
            for path in PATHS
        )
        and play("finish_dead", 1, state="starting").kept
        and all(
            play("verify", 1, state="working", hive=hive, reported=reported).kept
            and play("verify", None, state="working", hive=hive, reported=reported).kept is not reported
            for hive in ("", "home")
            for reported in (False, True)
        )
    )
