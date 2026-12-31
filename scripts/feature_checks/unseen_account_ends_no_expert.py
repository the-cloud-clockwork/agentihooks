import json
import os
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from scripts.hive import scope
from scripts.inbox.seats import seat_address
from scripts.swarm import idle, live_binding, naming, tick
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

SLUG: str = cast(Any, naming).swarm_name("a1b2c3")
NOW = 1_800_000_000_000


@dataclass(frozen=True)
class Played:
    kept: bool
    retired: bool
    actions: list[str]
    report: dict[str, Any]


def play(
    account: str | None,
    age: int | None,
    hive: str = "",
    beat_hive: str = "",
    changes: dict[str, Any] | None = None,
) -> Played:
    from scripts.hub import reconciler
    from scripts.swarm import fresh_proof
    from scripts.tick.steps import observe

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    store.create(SwarmConfig(SLUG, "/repo", 1, 0))
    name = store.next_name(SLUG, "expert")
    agent = store.start_execution(
        SLUG,
        AgentRecord(
            name,
            "expert",
            "expert-1",
            seat=seat_address(SLUG, "expert-1"),
            hive=hive,
            harness="claude",
            profile="expert",
            account="assigned",
            model="opus",
            effort="high",
            started_at=1,
            launched_at=1,
        ),
    )
    if age is not None:
        key = idle.key(SLUG, "heartbeat", name, f"{scope.root(beat_hive)}:swarm")
        store.redis.set(key, json.dumps({"state": idle.WORKING, "at": NOW - age}))
    facts: dict[str, Any] = {**cast(Any, live_binding).assignment(agent), "hooks": True}
    if account is None:
        del facts["account"]
    else:
        facts["account"] = account
    facts.update(changes or {})

    def bindings(agents: list[AgentRecord]) -> dict[str, dict[str, Any]]:
        return {name: facts}

    runtime = SimpleNamespace(live_names=lambda: {name}, bindings=bindings)
    with (
        patch.dict(os.environ, {"AGENTIHOOKS_MASTER_FALLBACK_MINUTES": "2"}),
        scope.one_pass(),
        patch.object(reconciler, "hub_started", return_value=frozenset()),
        patch.object(tick, "_retire_or_stop", return_value=True) as retire,
        patch.object(tick, "_stop_hive", return_value="") as stop,
        patch.object(tick, "_drop", return_value=""),
    ):
        actions = cast(Any, observe)._verify(SLUG, store, SimpleNamespace(), runtime, {}, NOW)
    current = next((record for record in store.agents(SLUG) if record.name == name), None)
    retired = retire.called and stop.called
    kept = current == agent and not retire.called and not stop.called
    report = json.loads(store.redis.hget(store.key(SLUG, "live-bindings"), name))
    return Played(kept, retired, actions, report)


def check() -> bool:
    return (
        all(
            play(account, 1, hive, beat_hive).kept
            and play(account, 119_999, hive, beat_hive).kept
            and play("different", 1, hive, beat_hive).retired
            and play(account, 120_000, hive, beat_hive).retired
            and play(account, None, hive, beat_hive).retired
            for account in (None, "")
            for hive, beat_hive in (("", ""), ("home", "home"), ("home", ""))
        )
        and play("", 1, changes={"home": "", "profile": "", "hooks": False}).retired
        and play("", 1, changes={"process": False}).retired
    )
