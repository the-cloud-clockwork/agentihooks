"""Live check that the installed bus creates a listed store with three copies, leaves one that exists as it is and lists
none by default, on a stand in for the message server that only keeps what it was asked."""

import asyncio
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

SWARM = "crew"
LISTED = "inbox,names"
OTHER_STREAM = 10060


class _Server:
    """The streams it was asked to create or change, each with its replica count, and how many writes it was asked to
    pass on. The first ``late`` writes to a new stream find nobody who listens."""

    def __init__(self, late: int = 0) -> None:
        self.streams: dict[str, Any] = {}
        self.late, self.unheard, self.asked = late, 0, 0
        self.made = datetime.now(UTC)

    def forget(self) -> None:
        """Listen late again, as the server another process is connected to does."""
        self.unheard = self.late

    def counts(self) -> list[int]:
        return [config.num_replicas for config in self.streams.values()]

    async def stream_info(self, name: str, new: bool = False) -> SimpleNamespace:
        from nats.js.errors import NotFoundError

        if name not in self.streams:
            raise NotFoundError
        return SimpleNamespace(
            config=self.streams[name],
            state=SimpleNamespace(messages=0),
            cluster=SimpleNamespace(leader="other"),
            did_create=new,
            created=self.made,
        )

    async def add_stream(self, config: Any, name: str | None = None, num_replicas: int = 1) -> SimpleNamespace:
        from nats.js.errors import APIError

        from scripts.events.nats_replicas import NAME_IN_USE

        asked = replace(config, name=name or config.name, num_replicas=num_replicas)
        new = asked.name not in self.streams
        if self.streams.setdefault(asked.name, asked) != asked:
            raise APIError(err_code=NAME_IN_USE)
        if new:
            self.forget()
        return await self.stream_info(asked.name, new)

    async def publish(self, subject: str, *_: Any, **__: Any) -> None:
        from nats.js.errors import APIError, NoStreamResponseError

        self.asked += 1
        if self.unheard:
            self.unheard -= 1
            raise NoStreamResponseError
        raise APIError(err_code=OTHER_STREAM)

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


def waited() -> bool:
    """Both new stores are asked for until the third write is passed on, by a second process that opens them at once
    too, and an hour later they open unasked."""
    server = _Server(late=2)
    _open(server, LISTED)
    new, first_left = server.asked, server.unheard
    server.forget()
    _open(server, LISTED)
    second, second_left = server.asked, server.unheard
    server.made -= timedelta(hours=1)
    _open(server, LISTED)
    return new >= 6 and (first_left, second_left) == (0, 0) and server.asked == second
