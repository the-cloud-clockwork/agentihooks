import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch


def _requests(count: int) -> int:
    from scripts.hive import scope
    from scripts.hub import reconciler
    from scripts.swarm import fresh_checks, live_binding, name_state, naming
    from scripts.swarm.store import AgentRecord
    from scripts.tick.steps import observe

    counted: Any = fresh_checks
    binding: Any = live_binding
    steps: Any = observe
    store, names, held = counted._counting_store(count)
    agents = [
        replace(
            agent,
            name=naming.build("engineer", "abc123", number),
            task=f"task-{number}",
            hive="",
            harness="claude",
            profile="engineer",
        )
        for number, agent in enumerate(held, 1)
    ]

    def absent_fields(key: str, fields: list[str]) -> list[None]:
        return [None] * len(fields)

    store.agents.return_value = agents
    store.redis.hmget.side_effect = absent_fields
    store.redis.hscan.return_value = (0, {})
    store.redis.hgetall.return_value = {}
    facts = {agent.name: {**binding.assignment(agent), "hooks": True} for agent in agents}

    def bindings(listed: list[AgentRecord]) -> dict[str, Any]:
        return {agent.name: facts[agent.name] for agent in listed}

    runtime = SimpleNamespace(bindings=bindings, live_names=lambda: set(facts))
    bus = SimpleNamespace(from_environ=lambda: SimpleNamespace(backend="memory"))
    rows = {agent.task: {"id": agent.task, "state": "claimed", "claimed_by": agent.name} for agent in agents}
    with (
        patch.object(scope, "member", return_value="probe"),
        patch.object(name_state, "shared_store", return_value=names),
        patch.object(reconciler, "BusConfig", bus),
        scope.one_pass(),
    ):
        scope.joined(store.redis)
        actions = steps._verify("probe", store, Mock(), runtime, rows, 1)
    reports = {
        name: json.loads(raw)
        for call in store.redis.hset.call_args_list
        for name, raw in call.kwargs.get("mapping", {}).items()
    }
    if actions or set(reports) != set(facts) or any(row["state"] != "matching" for row in reports.values()):
        return -count
    return sum(len(mock.mock_calls) for mock in (store.agents, store.redis, names))


def batched_reads() -> bool:
    one = _requests(1)
    return one > 0 and _requests(8) == one
