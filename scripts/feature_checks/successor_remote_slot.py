import json
import os
from contextvars import Context
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

from scripts import launch_admission as guard
from scripts.hive import admission, headroom, registry
from scripts.hive.launch import HiveLaunch
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.records import Record
from scripts.swarm import commands, lease, local_slots, naming
from scripts.swarm.store import RedisStore, SwarmConfig

SLUG = "slot-proof-swarm"
HIVE = "slot-proof-hive"
SUCCESSOR, ORDINARY = (naming.build("engineer", "a1b2c3", number) for number in (1, 2))


class Records:
    def __init__(self) -> None:
        self.bus = SimpleNamespace(_nc=SimpleNamespace(stats={"reconnects": 0}, is_connected=True))
        self.logins = self
        self._revision = 0
        self._held: dict[str, Record] = {}

    def put(self, key: str, value: bytes | None) -> None:
        self._revision += 1
        self._held[key] = Record(value, self._revision)

    def get(self, key: str) -> Record:
        return self.many([key])[key]

    def many(self, keys: list[str]) -> dict[str, Record]:
        return {key: self._held.get(key, Record(None, 0)) for key in keys}

    def at_once(self, keys: list[str]) -> tuple[dict[str, Record], bool]:
        return self.many(keys), True

    def below(self, root: str, beside: str = "", revision: int = 0) -> dict[str, Record]:
        return self.since(root, 0, revision)

    def since(self, root: str, after: int, revision: int) -> dict[str, Record]:
        return self.many(
            [key for key, one in self._held.items() if key.startswith(f"{root}.") and one.revision > after]
        )

    def now_ms(self) -> int:
        return 1_800_000_000_000

    def verify(self, step: Any, keys: list[str]) -> None:
        pass

    def commit(self, step: Any) -> None:
        for key, write in {**step.fresh, **step.unchecked, **step.writes}.items():
            self.put(key, write.value)


def _play(resource: str, first: str) -> bool:
    records = Records()
    records.put(GATE, ON_RECORDS.encode())
    store = RedisStore(StoreClient(lambda: cast(Any, records)))
    store.create(SwarmConfig(SLUG, "agentihooks", 10, 10, local_max_agents=10))
    reading = {"cpus": 1000, "load5": 0, "total_mb": 100000, "available_mb": 100000}
    if resource == admission.CPU:
        reading["cpus"] = 1
    else:
        reading["available_mb"] = 20000 + admission.AGENT_MB
    reading["measured_at"] = lease.now_ms(store)
    store.redis.set(headroom.key(HIVE), json.dumps(reading))
    launcher = HiveLaunch(store, SLUG, cast(Any, None), Mock())
    request = cast(Any, SimpleNamespace(name=ORDINARY, lane="eng", task={"id": "ordinary"}))
    selected = cast(
        Any, SimpleNamespace(hive=HIVE, master_placement=None, first=False, profile=SimpleNamespace(profile="engineer"))
    )
    environ = {guard.SWARM: SLUG, guard.LANE: "eng", guard.SESSION: "not-live"}
    with (
        patch.dict(os.environ, {admission.AGENT_CPU_ENV: "0.5"}),
        patch.object(guard, "connect", return_value=store),
        patch.object(guard, "sessions", return_value=[]),
        patch.object(guard, "hive_id", return_value=HIVE),
        patch.object(commands, "hive_id", return_value="controller"),
        patch.object(local_slots, "live", return_value=set()),
        patch.object(headroom, "measure", return_value=reading),
        patch.object(registry, "show", return_value={"max_agents": 10}),
    ):
        if admission.room(reading).room != 1:
            return False
        try:
            if first == "ordinary":
                if launcher.reserve_room(request, selected):
                    return False
                try:
                    guard.check(environ, SUCCESSOR, "claude")
                except RuntimeError as error:
                    return str(error).startswith("hive room cap") and admission.pending(store.redis, HIVE) == 1
                return False
            if not guard.check(environ, SUCCESSOR, "claude"):
                return False
            return bool(launcher.reserve_room(request, selected)) and admission.pending(store.redis, HIVE) == 1
        finally:
            guard.finish(False)


def holds() -> bool:
    outcomes = [
        Context().run(_play, resource, first)
        for resource in (admission.CPU, admission.RAM)
        for first in ("ordinary", "successor")
    ]
    return all(outcomes)
