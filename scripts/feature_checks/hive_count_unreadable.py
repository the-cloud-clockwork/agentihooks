"""Live checks that the installed hive listing counts its agents past one swarm whose agent list cannot be read and past
one hive whose process report cannot be read, over a store in memory."""

import contextlib
import io
import json
import os
import time
from collections.abc import Generator
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

HEALTHY, BROKEN, HIVE, BESIDE = "healthy-probe", "broken-probe", "probe", "probe-beside"
CAP = 3


@contextlib.contextmanager
def _store_with(*hives: str) -> Generator[Any]:
    """A store in memory with the two swarms and the given hives, each capped at CAP."""
    from scripts.events import state
    from scripts.hive import both_stores, registry, scope
    from scripts.inbox import bus
    from scripts.swarm import agent_lists, engine_migration, fresh_proof
    from scripts.swarm.store import RedisStore, SwarmConfig

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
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
        for hive in hives:
            registry.register(store.redis, hive, hive, ["/probe"])
            registry.beat(store.redis, hive, {"heartbeat_at": int(time.time() * 1000), "max_agents": CAP})
        yield store


def counts_on() -> bool:
    """Whether a hive with one running agent of a swarm whose list is torn counts it by the process it reports, then by
    the last good list once the report is gone, and is full with neither, each time with one line that names the swarm
    and never the healthy one."""
    from scripts.hive import launch, registry
    from scripts.swarm.store import AgentRecord

    sessions = f"{registry.key(HIVE)}:sessions"

    def count() -> tuple[int, bool]:
        """The agents counted on the hive, and whether one line named the broken swarm alone."""
        with contextlib.redirect_stderr(io.StringIO()) as said:
            [hive] = launch.loaded_hives(store)
        return hive["agents"], [line.split()[1] for line in said.getvalue().splitlines()] == [f"swarm={BROKEN}"]

    with _store_with(HIVE) as store:
        listed = store.key(BROKEN, "agents")
        name = store.next_name(BROKEN, "eng", int(time.time() * 1000))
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


def lists_on() -> bool:
    """Whether a hive whose process report is torn is listed as full with one line that names it, and the hive beside
    it with the one process it reports."""
    from scripts.hive import launch, registry

    with _store_with(HIVE, BESIDE) as store, contextlib.redirect_stderr(io.StringIO()) as said:
        store.redis.set(f"{registry.key(HIVE)}:sessions", "{")
        store.redis.set(f"{registry.key(BESIDE)}:sessions", json.dumps({"claude:one": 1}))
        found = {hive["id"]: hive["agents"] for hive in launch.loaded_hives(store)}
    named = [f"hive {HIVE} process report unreadable" in line for line in said.getvalue().splitlines()]
    return found == {HIVE: CAP, BESIDE: 1} and named == [True]
