"""Live check that the installed bus asks a read again whose connection fell and one of a stream that is offline for a
moment, and sends a request that changes the server once. The server is held in memory, so none is asked."""

import asyncio
from types import SimpleNamespace
from typing import Any

LIMIT_S = 5.0


class _Restarting:
    """Takes a record read and falls before it answers; asked again on the new connection it answers that it holds
    none of the records."""

    max_payload = 1_000_000
    subject = "_INBOX.probe"

    def __init__(self) -> None:
        self.asked = 0

    def new_inbox(self) -> str:
        return self.subject

    async def subscribe(self, subject: str) -> "_Restarting":
        return self

    async def unsubscribe(self) -> None:
        return None

    async def publish(self, subject: str, data: bytes, reply: str) -> None:
        self.asked += 1

    async def next_msg(self, timeout: float) -> SimpleNamespace:
        from scripts.events import nats

        if self.asked == 1:
            client: Any = self
            await nats._Lifecycle(client).reconnected()  # pyright: ignore[reportPrivateUsage]
            await asyncio.sleep(LIMIT_S)
        headers = {"Status": "204", "Nats-Last-Sequence": "0", "Nats-UpTo-Sequence": "7", "Nats-Num-Pending": "0"}
        return SimpleNamespace(data=b"", headers=headers)


async def _read_again() -> bool:
    from scripts.inbox.records import Records

    server = _Restarting()
    config, refusals = SimpleNamespace(credentials=None), SimpleNamespace(naming=lambda bucket, since: None)
    bus: Any = SimpleNamespace(_config=config, _nc=server, _js=server, _refusals=refusals)
    found = await Records(bus, "probe")._together(["a"])  # pyright: ignore[reportPrivateUsage]
    return found == ({}, 7, 0) and server.asked == 2


async def _sent(request: str) -> int:
    """How often request is sent to a stream that is offline the first time."""
    from nats.js.errors import ServerError

    from scripts.events.nats import Refusals

    asks: list[str] = []

    async def ask(subject: str, req: bytes, timeout: float) -> dict[str, Any]:
        asks.append(subject)
        if len(asks) == 1:
            raise ServerError(code=500, err_code=10118, description="stream is offline")
        return {}

    try:
        await Refusals().ending(ask)(f"$JS.API.{request}.PROBE")
    except ServerError:
        pass
    return len(asks)


async def _holds() -> bool:
    return await _read_again() and (await _sent("STREAM.INFO"), await _sent("STREAM.PURGE")) == (2, 1)


def asked_again() -> bool:
    try:
        return asyncio.run(asyncio.wait_for(_holds(), LIMIT_S))
    except TimeoutError:
        return False
