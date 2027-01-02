"""Live check that the hub registers the install wait an agent declared on a hive, and that a wait the hub refuses is
ended. The store, the bus and the hive are stand ins."""

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

SLUG = "probe"
HIVE = "probe-hive"
TARGET = f"https://github.com/example/project/commit/{'a' * 40}"


def holds() -> bool:
    """Whether the hive's wait reaches the install's list through its own hub subject alone, and a refused one is
    gone."""
    from scripts.hive import agent_hives, scope
    from scripts.hub import slots
    from scripts.inbox.store import now_ms
    from scripts.swarm import fresh_proof, idle, naming, waits
    from scripts.swarm.store import PREFIX, AgentRecord, SwarmError

    name = naming.build("engineer", "999999", 1)
    agent = AgentRecord(name, "eng", "task")

    def named(_slug: str, _names: list[str]) -> list[AgentRecord]:
        return [agent]

    store: Any = SimpleNamespace(redis=fresh_proof.memory_client(), agents_named=named)
    here = [HIVE]
    subjects: list[str] = []

    def request(subject: str, data: bytes, _timeout_ms: int) -> bytes:
        subjects.append(subject)
        here[0] = ""
        try:
            admitter: Any = SimpleNamespace(store=store)
            return slots.handle(Mock(), subject, data, now_ms, admitter)
        finally:
            here[0] = HIVE

    def declare() -> dict[str, Any] | None:
        at = now_ms()
        on = waits.on("install", TARGET, task="task")
        waits.declare_wait(store.redis, SLUG, name, at + 3_600_000, "", at, on=on)
        return idle.wait(store.redis, SLUG, name)

    def member() -> str:
        return here[0]

    def host(*_: object) -> str:
        return HIVE

    def resolve(_registry: object, given: str) -> str:
        return given

    with (
        patch.object(scope, "member", member),
        patch.object(scope, "host", host),
        patch.object(naming.NameRegistry, "resolve", resolve),
        patch("scripts.events.factory.open_bus", return_value=Mock(request=request)),
    ):
        with patch.object(agent_hives, "hive_of", return_value=HIVE):
            held = declare()
        waiting = [json.loads(raw) for raw in store.redis.hgetall(f"{PREFIX}:{SLUG}:install-waiting").values()]
        if subjects != [f"slots.{SLUG}.{HIVE}"] or waiting != [{"name": name, "task": "task", "wait": held}]:
            return False
        with patch.object(agent_hives, "hive_of", return_value="another-hive"):
            try:
                declare()
            except SwarmError:
                return idle.wait(store.redis, SLUG, name) is None
    return False
