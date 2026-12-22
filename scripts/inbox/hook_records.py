"""The swarm's keys for a hook, a process that lives for a fraction of a second. It follows the gate as every other client
does, but it provisions nothing, no wait is long, and a gate that is held refuses at once instead of holding the tool call.
"""

import asyncio
from collections.abc import Coroutine
from dataclasses import replace
from typing import Any

from redis.exceptions import ConnectionError as RedisConnectionError

from scripts.inbox.record_client import BUCKET, HELD, ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering, as_redis

CONNECT_S = 0.25
ANSWER_S = 1.0


class Brief(Answering):
    def _run(self, call: Coroutine[Any, Any, Any]) -> Any:
        return super()._run(asyncio.wait_for(call, ANSWER_S))


class HookClient(StoreClient):
    def on_records(self) -> bool:
        side = self._gate()
        if side == HELD:
            raise RedisConnectionError("the swarm's keys are moving between Redis and NATS; try again")
        return side == ON_RECORDS


def open_briefly() -> Brief:
    """The store's bucket over a connection of this process that asks the server for nothing else."""
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    config = BusConfig.from_environ()
    if config.backend != "nats":
        raise RedisConnectionError("AGENTIHOOKS_SWARM_STORE is records and this process has no NATS settings")
    with as_redis():
        return Brief(open_bus(replace(config, provision=False, scoped=True, connect_s=CONNECT_S)), BUCKET)


def follow(client: Any) -> HookClient:
    return HookClient(client, open_briefly)
