"""Live check that the installed bus creates a listed store with three copies, leaves one that exists as it is and lists
none by default, on a stand in for the message server that only keeps what it was asked."""

import asyncio
import threading
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

SWARM = "crew"
LISTED = "inbox,names"


class _Server:
    """The streams it was asked to create or change, each with its replica count."""

    def __init__(self) -> None:
        self.streams: dict[str, Any] = {}

    def counts(self) -> list[int]:
        return [config.num_replicas for config in self.streams.values()]

    async def stream_info(self, name: str) -> SimpleNamespace:
        from nats.js.errors import NotFoundError

        if name not in self.streams:
            raise NotFoundError
        return SimpleNamespace(config=self.streams[name], state=SimpleNamespace(messages=0))

    async def add_stream(self, config: Any, name: str | None = None, num_replicas: int = 1) -> SimpleNamespace:
        from nats.js.errors import APIError

        from scripts.events.nats_replicas import NAME_IN_USE

        asked = replace(config, name=name or config.name, num_replicas=num_replicas)
        if self.streams.setdefault(asked.name, asked) != asked:
            raise APIError(err_code=NAME_IN_USE)
        return await self.stream_info(asked.name)

    async def update_stream(self, config: Any) -> SimpleNamespace:
        self.streams[config.name] = config
        return await self.stream_info(config.name)

    async def key_value(self, bucket: str) -> "_Server":
        return self


def _open(server: _Server, listed: str) -> list[int]:
    """The replica counts of a swarm's inbox and of a plain store after a process with that list opened both."""
    from scripts.events.config import COPIED_STORES_ENV, BusConfig
    from scripts.events.nats import NatsBus
    from scripts.events.nats_state import ScopedStateStore

    bus: Any = SimpleNamespace(
        _config=BusConfig.from_environ({COPIED_STORES_ENV: listed}),
        _js=server,
        _loop=SimpleNamespace(run=asyncio.run),
        _lock=threading.Lock(),
        _buckets={},
        _refusals=None,
    )
    ScopedStateStore(bus, SWARM, "inbox")
    NatsBus.state(bus, "names")
    return server.counts()


def held() -> bool:
    old = _Server()
    return (_open(_Server(), LISTED), _open(old, ""), _open(old, LISTED)) == ([3, 3], [1, 1], [1, 1])
