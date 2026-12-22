"""Redis publish and subscribe over plain NATS subjects: a message reaches whoever listens now and is never kept."""

import asyncio
import contextlib
import queue
from collections.abc import Iterator
from typing import Any

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError

from scripts.events.record_names import BELL
from scripts.inbox.record_store import as_redis
from scripts.inbox.records import key_of, parts_of


def publish(bus: Any, channel: str, message: str | bytes) -> None:
    data = message if isinstance(message, bytes) else message.encode()

    async def ring() -> None:
        await bus._nc.publish(BELL + key_of(channel), data)

    with as_redis():
        bus._loop.run(ring())


class Bell:
    """The part of a redis-py PubSub the listeners use."""

    def __init__(self, bus: Any) -> None:
        self._bus = bus
        self._held: dict[str, Any] = {}
        self._heard: queue.SimpleQueue[dict[str, Any]] = queue.SimpleQueue()
        self._since = 0

    def _cuts(self) -> int:
        """How often the connection was lost, one it has not got back included."""
        nc = self._bus._nc
        return nc.stats["reconnects"] + (not nc.is_connected)

    @property
    def subscribed(self) -> bool:
        return bool(self._held)

    def subscribe(self, *channels: str) -> None:
        async def heard(message: Any) -> None:
            channel = parts_of(message.subject.removeprefix(BELL))[0]
            self._heard.put({"type": "message", "pattern": None, "channel": channel, "data": message.data.decode()})

        async def listen(channel: str) -> Any:
            held = await self._bus._nc.subscribe(BELL + key_of(channel), cb=heard)
            await self._bus._nc.flush()
            return held

        if not self._held:
            self._since = self._cuts()
        for channel in channels:
            with as_redis():
                self._held[channel] = self._bus._loop.run(listen(channel))
            self._heard.put({"type": "subscribe", "pattern": None, "channel": channel, "data": len(self._held)})

    def get_message(self, ignore_subscribe_messages: bool = False, timeout: float | None = 0.0) -> Any:
        """The next message, what came before a cut first. After a cut it fails, because what rang meanwhile is lost."""
        try:
            found = self._heard.get(block=timeout != 0, timeout=timeout or None)
        except queue.Empty:
            if self._held and self._cuts() != self._since:
                raise RedisConnectionError("nats dropped the connection; subscribe again") from None
            return None
        return None if ignore_subscribe_messages and found["type"] == "subscribe" else found

    def listen(self) -> Iterator[dict[str, Any]]:
        while self._held:
            if (found := self.get_message(timeout=1.0)) is not None:
                yield found

    def unsubscribe(self) -> None:
        held, self._held = self._held, {}

        async def leave() -> None:
            await asyncio.gather(*(one.unsubscribe() for one in held.values()))

        with as_redis():
            self._bus._loop.run(leave())

    def close(self) -> None:
        with contextlib.suppress(RedisError):
            self.unsubscribe()
