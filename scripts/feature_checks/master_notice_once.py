import json
import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

SLUG, NOW = "probe", 1_800_000_000_000


def _episode(seated: bool, visible: bool = True) -> bool:
    from scripts.events import state
    from scripts.hive import scope
    from scripts.inbox import bus, record_bell
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof, idle, master_alarm, master_start, tick_master
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig

    lab = cast(Any, fresh_proof)
    master_tick = cast(Any, tick_master)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    sent: list[tuple[str, str]] = []

    def tell(_sender: str, address: str, text: str, **_options: Any) -> None:
        sent.append((address, text))

    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}),
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(InboxStore, "send", side_effect=tell),
    ):
        store.create(SwarmConfig(SLUG, "/repo", 1, 0))
        store.update(SLUG, state="running")
        worker: str = store.next_name(SLUG, "eng")
        store.start_execution(SLUG, AgentRecord(worker, "eng", "proof", state="working", seat=f"eng-1@{SLUG}"))
        live = {worker}
        runtime = SimpleNamespace(live_names=lambda: set(live))
        ledger: Any = MagicMock()

        def bind() -> None:
            name: str = store.next_name(SLUG, MASTER)
            hive = "" if visible else "proof-hive"
            store.start_execution(
                SLUG,
                AgentRecord(
                    name, MASTER, MASTER, state="working", seat=f"master-2@{SLUG}", hive=hive, started_at=NOW - 10
                ),
            )
            if visible:
                live.add(name)
            key = idle.key(SLUG, "heartbeat", name, f"{scope.root(hive)}:swarm")
            store.redis.set(key, json.dumps({"at": NOW, "state": "working"}))

        def no_launch() -> list[str]:
            return []

        if seated:
            bind()
        for at in (NOW, NOW + 1, NOW + 2):
            master_tick.run(SLUG, store, ledger, runtime, at, no_launch, {})
            master_start.failed(store, SLUG, "front door launch refused", at)
            master_alarm.run(SLUG, store, runtime, "", {}, at)
        if seated:
            return sent == []
        down = master_alarm.NOTICE.format(slug=SLUG, error="front door launch refused", name=worker)
        if sent != [(worker, down)]:
            return False
        bind()
        for at in (NOW + 3, NOW + 4, NOW + 5):
            master_tick.run(SLUG, store, ledger, runtime, at, no_launch, {})
            master_alarm.run(SLUG, store, runtime, "", {}, at)
        return sent == [(worker, down), (worker, master_alarm.BACK.format(slug=SLUG))]


def checked() -> bool:
    return _episode(True) and _episode(True, False) and _episode(False)
