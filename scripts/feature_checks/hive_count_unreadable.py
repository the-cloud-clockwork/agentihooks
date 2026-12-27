"""Live check that the installed hive listing counts its agents past one swarm whose agent list cannot be read, over a
store in memory."""

import contextlib
import io
import json
import os
import time
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

HEALTHY, BROKEN, HIVE = "healthy-probe", "broken-probe", "probe"
CAP = 3


def counts_on() -> bool:
    """Whether a hive with one running agent of a swarm whose list is torn counts it by the process it reports, then by
    the last good list once the report is gone, and is full with neither, each time with one line that names the swarm
    and never the healthy one."""
    from scripts.events import state
    from scripts.hive import both_stores, launch, registry, scope
    from scripts.inbox import bus
    from scripts.swarm import agent_lists, engine_migration, fresh_proof
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    now, listed = int(time.time() * 1000), store.key(BROKEN, "agents")
    sessions = f"{registry.key(HIVE)}:sessions"

    def count() -> tuple[int, bool]:
        """The agents counted on the hive, and whether one line named the broken swarm alone."""
        with contextlib.redirect_stderr(io.StringIO()) as said:
            [hive] = launch.loaded_hives(store)
        return hive["agents"], [line.split()[1] for line in said.getvalue().splitlines()] == [f"swarm={BROKEN}"]

    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}),
        patch.dict(agent_lists.__dict__, {"_KEPT": {}, "_SAID": {}}),
        patch.object(state, "backend", return_value="redis"),
        patch.object(both_stores, "buckets", return_value=frozenset()),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(engine_migration, "repo_origin", return_value=""),
    ):
        for slug in (HEALTHY, BROKEN):
            store.create(SwarmConfig(slug, "/probe", 1, 1))
        registry.register(store.redis, HIVE, HIVE, ["/probe"])
        registry.beat(store.redis, HIVE, {"heartbeat_at": now, "max_agents": CAP})
        name = store.next_name(BROKEN, "eng", now)
        agent = AgentRecord(name, "eng", "task", harness="claude", account="one", hive=HIVE, seat=f"eng-1@{BROKEN}")
        execution = store.start_execution(BROKEN, agent).execution_id
        store.redis.hset(listed, "torn", "{")
        found = [count()]
        store.redis.set(sessions, json.dumps({"claude:one": 1, "_executions": {"claude:one": [execution]}}))
        found.append(count())
        store.redis.delete(sessions)
        store.redis.hdel(listed, "torn")
        launch.loaded_hives(store)
        store.redis.hset(listed, "torn", "{")
        found.append(count())
    return found == [(CAP, True), (1, True), (1, True)]
