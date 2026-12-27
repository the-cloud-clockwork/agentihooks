"""Live check that the installed code binds a reader whose stored settings are unchanged without a write, and writes a
changed setting once, on a stand in for the message server that keeps and fills settings as the server does."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any


class _Server:
    """The settings of one reader as the server keeps them, and how often they were written."""

    def __init__(self) -> None:
        self.kept: Any = None
        self.writes = 0

    async def consumer_info(self, stream: str, durable: str) -> Any:
        from nats.js.errors import NotFoundError

        if self.kept is None:
            raise NotFoundError
        return SimpleNamespace(config=self.kept, created=datetime.now(UTC))

    async def add_consumer(self, stream: str, config: Any) -> Any:
        self.writes += 1
        filled = replace(
            config, name=config.durable_name, max_waiting=512, max_ack_pending=1000, metadata={"level": "1"}
        )
        self.kept = replace(filled, ack_wait=config.backoff[0]) if config.backoff else filled
        return await self.consumer_info(stream, config.durable_name)

    async def pull_subscribe_bind(self, durable: str, stream: str) -> None:
        return None


def unchanged_unwritten() -> bool:
    """Whether a second bind of a reader makes no write, and a bind with another setting makes one and keeps it."""
    from scripts.events import nats
    from scripts.events.config import QueuePolicy

    plain, stepped = QueuePolicy(ack_wait_ms=1_000), QueuePolicy(ack_wait_ms=1_000, backoff_ms=(200, 400))
    server: Any = _Server()
    loop: Any = SimpleNamespace(run=asyncio.run)
    seen: list[tuple[int, float]] = []
    for policy in (plain, plain, stepped, stepped):
        nats.NatsEventLog(loop, server, policy, nats.EVENT_STREAM, True).consumer("probe", "swarm.>")
        seen.append((server.writes, server.kept.ack_wait))
    return seen == [(1, 1.0), (1, 1.0), (2, 0.2), (2, 0.2)]
