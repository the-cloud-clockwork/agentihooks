import json
import os
from contextvars import Context
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

from scripts import launch_admission as guard
from scripts.hive import admission, headroom, registry
from scripts.hive.launch import HiveLaunch
from scripts.swarm import commands, fresh_proof, lease, local_slots, naming
from scripts.swarm.store import RedisStore, SwarmConfig

SLUG = "slot-proof-swarm"
HIVE = "slot-proof-hive"
SUCCESSOR, ORDINARY = (naming.build("engineer", "a1b2c3", number) for number in (1, 2))


def _play(resource: str, first: str) -> bool:
    store = RedisStore(fresh_proof._lab_client(fresh_proof._LabRecords()))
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
    selected = cast(Any, SimpleNamespace(hive=HIVE, master_placement=None, first=False))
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
