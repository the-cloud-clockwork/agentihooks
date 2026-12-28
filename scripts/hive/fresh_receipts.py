import json
import os
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

from scripts.hive import account_slots, scope

OPERATION = "fresh_receipt"
Delivery = Callable[[dict[str, Any]], bool]


def local(redis: Any, receipt: dict[str, Any]) -> bool:
    from scripts.swarm import fresh_proof

    key = fresh_proof.field_key(receipt["slug"], receipt["task"])
    if not receipt["passed"]:
        return fresh_proof._unless_proven(redis, fresh_proof.RECEIPTS, key, receipt, receipt)
    redis.hset(fresh_proof.RECEIPTS, key, json.dumps(receipt))
    redis.hdel(fresh_proof.PENDING, key)
    redis.hdel(fresh_proof.BUILDS, key)
    return True


@contextmanager
def writer(redis: Any) -> Generator[Delivery, None, None]:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    hive = scope.member()
    bus: Any = None

    def send(receipt: dict[str, Any]) -> bool:
        nonlocal bus
        if not hive:
            return local(redis, receipt)
        swarm, agent = os.environ.get("AGENTIHOOKS_SWARM"), os.environ.get("AGENTIHOOKS_AGENT_NAME")
        if not (swarm and agent):
            raise account_slots.Unavailable("a hive receipt needs its live swarm agent")
        if bus is None:
            bus = open_bus(BusConfig.from_environ())
        return bool(
            account_slots.asker(bus, swarm, hive)({"op": OPERATION, "hive": hive, "agent": agent, "receipt": receipt})
        )

    try:
        yield send
    finally:
        if bus is not None:
            bus.close()
