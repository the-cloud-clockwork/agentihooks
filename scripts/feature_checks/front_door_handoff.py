"""Live check that the handoff of a front door master brings up its successor, played by the installed handoff command,
tick steps and transfer code over a store in memory and a home of its own. It starts no session, reads and writes
nothing of a real swarm and sends nothing."""

import os
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

SLUG, HARNESS, NOW_MS = "probe", "claude", 1_800_000_000_000


class Sessions:
    """The sessions of a made up host: the names alive, whether one asked to end stays, and each start with the names
    alive beside it."""

    def __init__(self) -> None:
        self.live: set[str] = set()
        self.stays = False
        self.seen: Callable[[Any], object] | None = None
        self.started: list[tuple[str, dict[str, Any], set[str]]] = []

    def live_names(self) -> set[str]:
        return set(self.live)

    def reported(self, agent: Any) -> bool:
        return agent.name in self.live

    def has_capacity(self, _config: Any) -> bool:
        return True

    def name_pane(self, _agent: Any) -> bool:
        return False

    def refusal(self, _agent: Any) -> dict[str, Any]:
        return {"process": 0, "refusal": "it stays"}

    def retire(self, agent: Any, homes: Any = ()) -> bool:
        if not self.stays:
            self.live.discard(agent.name)
        return not self.stays

    def observe(self, agent: Any) -> Any:
        """Tell what the pane shows, after what ``seen`` does while the pass already holds its copy of ``agent``."""
        from scripts.swarm.pane import PaneObservation

        seen, self.seen = self.seen, None
        if seen:
            seen(agent)
        return PaneObservation("working")

    def spawn(self, _config: Any, _lane: str, name: str, task: dict[str, Any]) -> Any:
        from scripts.swarm.tick import Placed

        self.started.append((name, task, self.live_names()))
        self.live.add(name)
        return Placed("", HARNESS)


def _pass(store: Any, sessions: Sessions) -> None:
    """One tick pass over the front door: its record is judged, then a missing master is started."""
    from scripts.swarm import tick
    from scripts.tick.steps import masters

    steps = cast(Any, tick)
    for agent in store.agents(SLUG):
        judging = steps._Reaping(SLUG, store, Mock(), sessions, {}, sessions.live_names(), NOW_MS)
        steps._reap_agent(judging, agent)
    cast(Any, masters)._launch_master(SLUG, store.config(SLUG), store, sessions, NOW_MS, False)


def _confirms(store: Any, transfer: str, agent: Any) -> bool:
    """Whether ``agent`` may confirm the transfer."""
    from scripts.handoff import transfers
    from scripts.swarm.store import SwarmError

    given = cast(Any, transfers).get(store, SLUG, transfer)
    try:
        transfers.confirm(store, SLUG, transfer, agent, given["next"], NOW_MS)
    except SwarmError:
        return False
    return True


def _played() -> bool:
    from scripts.handoff import contracts, transfers
    from scripts.inbox.seats import seat_address
    from scripts.swarm import cli, fresh_proof
    from scripts.swarm.seat_words_smoke import DOCUMENT
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig

    lab, sessions, seat = cast(Any, fresh_proof), Sessions(), seat_address(SLUG, MASTER)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    store.create(SwarmConfig(SLUG, "/repo", 1, 0, lanes={MASTER: {"agent": HARNESS}}))
    old: str = store.next_name(SLUG, MASTER)
    record = AgentRecord(old, MASTER, MASTER, seat=seat, state="working", started_at=NOW_MS)
    if contracts.problems(DOCUMENT, bool, store, SLUG, record):
        return False
    store.start_execution(SLUG, record)
    store.seats.occupy(seat, old, NOW_MS)
    sessions.live.add(old)

    ledger = Mock()
    ledger.task.return_value = None

    def hands_off(agent: Any) -> None:
        cast(Any, cli)._hand_off(store, SLUG, agent, DOCUMENT, "recycle", ledger)

    sessions.seen, sessions.stays = hands_off, True
    _pass(store, sessions)
    if [(agent.name, agent.state) for agent in store.agents(SLUG)] != [(old, "finished")]:
        return False
    _pass(store, sessions)
    if sessions.started or old not in sessions.live:
        return False
    sessions.stays = False
    _pass(store, sessions)
    if len(sessions.started) != 1:
        return False
    [(new, task, beside)], [holder] = sessions.started, store.agents(SLUG)
    given: dict[str, Any] = task["transfer"] or {}
    if beside or (holder.name, holder.seat) != (new, seat) or given.get("handoff") != DOCUMENT:
        return False
    others = [replace(holder, name=name) for name in (old, store.next_name(SLUG, MASTER))]
    if any(_confirms(store, given["id"], other) for other in others) or not _confirms(store, given["id"], holder):
        return False
    kept = cast(Any, transfers).get(store, SLUG, given["id"])
    return (kept["predecessor"], kept["successor"], kept["seat"], kept["continuity"].get("by")) == (old, new, seat, new)


def brings_up() -> bool:
    """Whether a front door master that hands off with a Handoff v2, while a tick pass holds an older copy of its
    record, stays finished once that pass wrote the copy back; whether no successor starts while the old session runs
    and one starts in the same seat with that handoff once it is gone; and whether only the holder of the seat confirms
    the handoff, which then stands confirmed there."""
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
