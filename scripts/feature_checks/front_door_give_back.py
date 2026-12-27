"""Live check of the installed give back: the front door of a made up swarm gets its duties back once its home hive beat
twice, over a store in memory. It reads and writes nothing of a real swarm or hive and sends nothing."""

import json
import os
from collections import Counter
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

SLUG, HOME, AWAY = "probe", "home", "spare"
NOW_MS = 1_800_000_000_000
FRONT, SECOND, OPERATOR = f"master@{SLUG}", f"master-2@{SLUG}", "operator"
WANTED = ([SECOND, FRONT, FRONT], FRONT, {FRONT: 1, SECOND: 1})


def returned(idle_day: bool = False) -> tuple[list[str], str, dict[str, int]]:
    """Who acts after a pass on the first beat of the home hive, on the second and once more, where the item the stand
    in took is then, and how many notes each address got. After an idle day the front door has no sign of life left and
    only the report of its hive says that it runs."""
    from scripts.events import state
    from scripts.hive import registry, reports, scope
    from scripts.inbox import bus, record_bell
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof, idle, progress_email
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
    from scripts.swarm_v2 import stand_in

    lab, now, acting = cast(Any, fresh_proof), [NOW_MS], list[str]()
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))

    def beating(_client: object, _hive: str) -> dict[str, int]:
        return {"heartbeat_at": now[0]}

    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}),
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(progress_email, "read", return_value=None),
        patch.object(registry, "show", beating),
        patch.object(stand_in, "time", SimpleNamespace(time=lambda: now[0] / 1000)),
    ):
        store.create(SwarmConfig(SLUG, "/repo", 1, 0))
        names: list[str] = []
        started_at = NOW_MS - (idle.BEAT_TTL_S * 1000 if idle_day else 1)
        for seat, hive in ((FRONT, HOME), (SECOND, AWAY)):
            name: str = store.next_name(SLUG, MASTER)
            place: dict[str, Any] = {"hive": hive, "runtime_target": {"host_id": hive}, "started_at": started_at}
            agent = store.start_execution(SLUG, AgentRecord(name, MASTER, seat.partition("@")[0], seat=seat, **place))
            store.seats.occupy(seat, name, 1)
            if idle_day:
                row = {"generation": agent.generation, "reported": True}
                report = {"names": [name], "executions": {agent.execution_id: row}, "observed_at": NOW_MS}
                store.redis.set(reports.key(hive), json.dumps(report))
            else:
                cast(Any, idle).beat(store.redis, SLUG, name, idle.WORKING, NOW_MS)
            names.append(name)
        inbox = InboxStore(store.redis)
        item = inbox.send(OPERATOR, FRONT, "a question")
        stand_in.open_record(store.redis, SLUG, 0, stand_in.Candidate(SECOND, AWAY), HOME, "a play", NOW_MS)
        stand_in.take_mail(store, SLUG)
        runtime = SimpleNamespace(live_names=lambda: {*names})
        for _ in range(3):
            now[0] += registry.BEAT_SECONDS * 1000
            stand_in.renew_lease(store.redis, SLUG, HOME, 240)
            stand_in.give_back(SLUG, store.config(SLUG), store, runtime, now[0])
            acting.append(stand_in.acting_seat(store.redis, SLUG))
        notes = Counter(
            seat
            for seat in (FRONT, SECOND, OPERATOR)
            for note in inbox.open_items(seat)
            if note.ref.startswith(stand_in.NOTE)
        )
        return acting, inbox.get(item.id).address, dict(notes)


def given_back() -> bool:
    """Whether the installed tick runs the step and it gives the duties back once, with one note to each master, also to
    a front door that sat idle for a day."""
    from importlib import import_module

    from scripts.tick import registry

    import_module("scripts.tick.steps.observe")
    listed = "front door give back" in {step.name for step in registry.steps()}
    return listed and returned() == WANTED and returned(idle_day=True) == WANTED


def main() -> int:
    if given_back():
        print("the front door gets its duties back once its home hive beat twice, and each master one note")
        return 0
    print(f"FAIL: the give back left {returned()} and after an idle day {returned(idle_day=True)}, not {WANTED}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
