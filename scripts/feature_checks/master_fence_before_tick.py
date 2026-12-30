import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

from scripts.feature_checks.front_door_handoff import NOW_MS, SLUG
from scripts.feature_checks.front_door_handoff import Sessions as HandoffSessions


class Sessions:
    def __init__(self, store: Any, old: str) -> None:
        self.runtime = HandoffSessions()
        self.live = self.runtime.live
        self.started = self.runtime.started
        self.store = store
        self.old = old
        self.marked_at_spawn: list[bool] = []
        self.unreadable = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self.runtime, name)

    def live_names(self) -> set[str]:
        from scripts.swarm.store import SwarmError

        if self.unreadable:
            raise SwarmError("the probe live list cannot be read")
        return self.runtime.live_names()

    def spawn(self, config: Any, lane: str, name: str, task: dict[str, Any]) -> Any:
        from scripts.swarm import master_move

        self.marked_at_spawn.append(master_move.superseded(self.store, SLUG, self.old))
        return self.runtime.spawn(config, lane, name, task)


def _scenario(live: bool = False) -> tuple[Any, Sessions, str]:
    from scripts.inbox.seats import seat_address
    from scripts.swarm import fresh_proof, operator_grace
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    store.create(SwarmConfig(SLUG, "/repo", 1, 0, lanes={MASTER: {"agent": "claude"}}))
    old = store.next_name(SLUG, MASTER)
    record = store.start_execution(
        SLUG, AgentRecord(old, MASTER, MASTER, seat=seat_address(SLUG, MASTER), state="working", started_at=NOW_MS)
    )
    store.seats.occupy(record.seat, old, NOW_MS)
    sessions = Sessions(store, old)
    if live:
        sessions.live.add(old)
    else:
        operator_grace.end(store, SLUG, record)
    return store, sessions, old


def _launch(store: Any, sessions: Sessions) -> Any:
    from scripts.tick.steps import masters

    return cast(Any, masters)._launch_master(SLUG, store.config(SLUG), store, sessions, NOW_MS, False)


def _refused(store: Any, old: str) -> bool:
    from types import SimpleNamespace

    from scripts.inbox import cli as inbox_cli
    from scripts.inbox.store import InboxError
    from scripts.swarm_v2.master_fence import Fence

    def apply(_doc: Any, _done: Any, _seen: Any) -> bool:
        return True

    context = SimpleNamespace(author=str, refused=[])
    fence = Fence(SLUG, connect=lambda: store.redis)
    applied = fence.apply({}, {"op": "join", "by": old}, context, apply)
    try:
        inbox_cli.refuse_replaced(store, old)
    except InboxError:
        return applied is False and bool(context.refused)
    return False


def _played() -> bool:
    from scripts.swarm import master_move
    from scripts.swarm.store import SwarmError

    store, sessions, old = _scenario()
    _launch(store, sessions)
    if sessions.marked_at_spawn != [True] or not _refused(store, old):
        return False

    store, sessions, old = _scenario(live=True)
    _launch(store, sessions)
    if sessions.started or master_move.superseded(store, SLUG, old):
        return False
    if store.seats.occupant(store.agents(SLUG)[0].seat).occupant != old:
        return False

    store, sessions, old = _scenario()
    before = store.agents(SLUG)
    sessions.unreadable = True
    try:
        _launch(store, sessions)
    except SwarmError:
        pass
    else:
        return False
    if sessions.started or master_move.superseded(store, SLUG, old) or store.agents(SLUG) != before:
        return False
    if store.seats.occupant(before[0].seat).occupant != old:
        return False
    sessions.unreadable = False
    _launch(store, sessions)
    return sessions.marked_at_spawn == [True] and _refused(store, old)


def check() -> bool:
    from hooks import config
    from scripts.events import state
    from scripts.handoff import envelope
    from scripts.hive import scope
    from scripts.inbox import bus, record_bell

    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}),
        patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(envelope, "build", return_value={}),
        patch.object(envelope, "with_orders", return_value={}),
    ):
        return _played()
