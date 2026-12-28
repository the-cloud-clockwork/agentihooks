import os
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

from scripts.hive import account_slots, scope

OPERATION = "fresh_receipt"
Delivery = Callable[[dict[str, Any]], bool]


@contextmanager
def writer(redis: Any) -> Generator[Delivery, None, None]:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    hive = scope.member()
    bus: Any = None

    def send(receipt: dict[str, Any]) -> bool:
        nonlocal bus
        if not hive:
            from scripts.swarm import fresh_proof

            return fresh_proof.store_receipt(redis, receipt)
        swarm, agent = os.environ.get("AGENTIHOOKS_SWARM"), os.environ.get("AGENTIHOOKS_AGENT_NAME")
        if not (swarm and agent):
            raise account_slots.Unavailable("a hive receipt needs its live swarm agent")
        if bus is None:
            bus = open_bus(BusConfig.from_environ())
        client: Any = account_slots
        return bool(client.asker(bus, swarm, hive)({"op": OPERATION, "hive": hive, "agent": agent, "receipt": receipt}))

    try:
        yield send
    finally:
        if bus is not None:
            bus.close()
