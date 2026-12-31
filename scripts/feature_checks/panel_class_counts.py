"""Live check that the data of the capacity panel counts the experts and slaves the agent list holds, over one swarm held
in memory with running experts. It starts nothing and reads no live swarm."""

import os
from collections import Counter
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

SLUG = "probe"
RUNNING = {"expert": 2, "slave": 1, "eng": 3, "master": 1}
ENDED = {"expert": 1, "slave": 1}


def counted() -> tuple[Counter[str], Counter[str]]:
    """The experts and slaves the agent list holds and those the published panel data names, finished ones left out."""
    from scripts.swarm import commands, fresh_proof, status
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    store: Any = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig(SLUG, "/repo", 3, 0))
    for state, lanes in (("working", RUNNING), ("finished", ENDED)):
        for lane, count in lanes.items():
            for _ in range(count):
                name: str = store.next_name(SLUG, lane)
                store.put_agent(SLUG, AgentRecord(name, lane, "", seat=f"{name}@{SLUG}", state=state))
    held = store.agents(SLUG)
    runtime: Any = SimpleNamespace(live_names=lambda: {agent.name for agent in held})
    report = status.status_report(store, SLUG, {"tasks": []}, runtime, found=[])
    commands.publish(store, SLUG, report, {})
    page: dict[str, list[dict[str, Any]]] = cast(Any, commands).view(store, SLUG)
    shown = [agent for agent in page["agents"] if agent["state"] != "finished"]
    return (
        Counter(agent.lane for agent in held if agent.state != "finished" and agent.lane in ENDED),
        Counter(agent["agent_class"] for agent in shown if agent["agent_class"] in ENDED),
    )


def equal() -> bool:
    """Whether the panel data names as many running experts and slaves as the agent list, and one of each at least."""
    from scripts.events import state
    from scripts.hive import scope
    from scripts.inbox import bus, record_bell

    with (
        TemporaryDirectory() as home,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": home}),
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
    ):
        listed, shown = counted()
    return listed == shown == {name: RUNNING[name] for name in ENDED}
