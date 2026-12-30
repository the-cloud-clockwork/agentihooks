import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from scripts.hive import account_slots, agent_hives, fresh_receipts, join_report, scope
from scripts.hub import slots
from scripts.swarm import fresh_proof


def holds() -> bool:
    entry = {"slug": "receipt-probe", "task": "probe", "check": "fresh-receipt-rule", "pr_url": "probe-landing"}
    receipt = {
        **entry,
        "repo": "probe/repo",
        "revision": "a" * 40,
        "session": "probe-session",
        "published_ms": 1000,
        "started_ms": 2001,
        "passed": False,
        "cannot_tell": "probe",
    }
    key = fresh_proof.field_key(entry["slug"], entry["task"])
    values = {(fresh_proof.PENDING, key): json.dumps(entry)}
    redis: Any = Mock()

    def lookup(name: str, field: str) -> str | None:
        return values.get((name, field))

    def write(name: str, field: str, value: str) -> None:
        values[name, field] = value

    def drop(name: str, field: str) -> str | None:
        return values.pop((name, field), None)

    def transact(body: Callable[[Any], Any], keys: tuple[str, ...]) -> Any:
        return body(redis)

    redis.hget.side_effect, redis.hset.side_effect = lookup, write
    redis.hdel.side_effect, redis.run_step.side_effect = drop, transact
    agent = SimpleNamespace(
        name="probe-agent",
        hive="probe-hive",
        state="working",
        seat="probe-seat",
        execution_id="probe-execution",
        generation=1,
        started_at=2000,
    )

    def agents(swarm: str, names: list[str]) -> list[Any]:
        return [agent]

    def occupants(swarm: str) -> dict[str, Any]:
        return {agent.seat: agent}

    store = SimpleNamespace(redis=redis, agents_named=agents, execution_registry=SimpleNamespace(occupants=occupants))
    admitter: Any = SimpleNamespace(store=store)
    bus: Any = Mock()

    def request(subject: str, data: bytes, timeout: int) -> bytes:
        return slots.handle(bus, subject, data, lambda: 3000, admitter)

    bus.request.side_effect = request
    report = {"session_id": "probe-session", "generation": 1, "status": "running", "started_at": 2000}
    with (
        patch.object(scope, "member", return_value=agent.hive),
        patch.object(agent_hives, "hive_of", return_value=agent.hive),
        patch.object(join_report, "read", return_value=report),
        patch("scripts.events.factory.open_bus", return_value=bus),
        patch.dict("os.environ", {"AGENTIHOOKS_SWARM": entry["slug"], "AGENTIHOOKS_AGENT_NAME": agent.name}),
        fresh_receipts.writer(redis) as send,
    ):
        if not send(receipt) or not send(receipt):
            return False
        kept = json.loads(values.get((fresh_proof.RECEIPTS, key), "{}"))
        if kept != receipt or redis.hset.call_count != 1 or (fresh_proof.PENDING, key) not in values:
            return False
        try:
            send({**receipt, "session": "another-session"})
        except account_slots.Unavailable:
            return bus.request.call_count == 3
    return False
