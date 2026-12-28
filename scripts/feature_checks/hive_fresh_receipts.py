import json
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
    redis.hget.side_effect = lambda name, field: values.get((name, field))
    redis.hset.side_effect = lambda name, field, value: values.update({(name, field): value})
    redis.hdel.side_effect = lambda name, field: values.pop((name, field), None)
    redis.run_step.side_effect = lambda body, keys: body(redis)
    agent = SimpleNamespace(
        name="probe-agent",
        hive="probe-hive",
        state="working",
        seat="probe-seat",
        execution_id="probe-execution",
        generation=1,
        started_at=2000,
    )
    store = SimpleNamespace(
        redis=redis,
        agents_named=lambda swarm, names: [agent],
        execution_registry=SimpleNamespace(occupants=lambda swarm: {agent.seat: agent}),
    )
    bus: Any = Mock()
    bus.request.side_effect = lambda subject, data, timeout: slots.handle(
        bus, subject, data, lambda: 3000, SimpleNamespace(store=store)
    )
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
