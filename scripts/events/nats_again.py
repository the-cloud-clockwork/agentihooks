"""Asks NATS again what got no answer because the connection fell or a stream was offline for a moment.

The client opens a new connection by itself and renews its subscriptions there, but it never sends a request again."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from nats.errors import NoRespondersError
from nats.errors import TimeoutError as BusTimeout
from nats.js.errors import APIError, KeyWrongLastSequenceError, NoStreamResponseError

from . import nats_replicas, nkey
from .bus import AGAIN_UNTIL

AGAIN_S = 10.0
PAUSE_S = 0.25
OFFLINE = 10118
CHANGED = frozenset({10071, 10164})
READS = (
    "INFO",
    "STREAM.INFO.",
    "STREAM.LIST",
    "STREAM.NAMES",
    "STREAM.MSG.GET.",
    "CONSUMER.INFO.",
    "CONSUMER.LIST.",
    "CONSUMER.NAMES.",
)

_WAITING: dict[int, set[asyncio.Future[None]]] = {}


class SentAgain(BusTimeout):
    """A write was sent a second time and then refused, which its own first sending may have caused."""


def reads(subject: str, prefix: str = nkey.DEFAULT_API) -> bool:
    """Whether a request to the JetStream API under prefix changes nothing on the server."""
    return subject.removeprefix(f"{prefix}.").startswith(READS)


def reconnected(nc: Any) -> None:
    """Wake every question that waits on nc, whose answer went to the connection that fell."""
    for waiting in _WAITING.get(id(nc), ()):
        if not waiting.done():
            waiting.set_result(None)


async def _ended(asking: asyncio.Future[Any]) -> None:
    asking.cancel()
    await asyncio.wait({asking})
    if not asking.cancelled():
        asking.exception()


async def ask[T](
    nc: Any,
    question: Callable[[], Awaitable[T]],
    refused: Callable[[], object] = lambda: None,
    away: tuple[type[Exception], ...] = (),
) -> T:
    """The answer to question, which reads or is a write the server takes once however often it is sent.

    It is asked again once nc is connected again or while the stream is offline or the error is one of away, until
    AGAIN_S after the first time or the end again_within set. Then the last error is raised. The first question ends by
    its own limit alone. refused says whether the server refused this login the question, which is not asked again."""
    ends = min(time.monotonic() + AGAIN_S, AGAIN_UNTIL.get())
    lost: Exception | None = None
    while True:
        waiting = _WAITING.setdefault(id(nc), set())
        renewed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        waiting.add(renewed)
        asking = asyncio.ensure_future(question())
        try:
            left = None if lost is None else max(0.0, ends - time.monotonic())
            await asyncio.wait({asking, renewed}, timeout=left, return_when=asyncio.FIRST_COMPLETED)
            lost = lost or BusTimeout()
            if asking.done():
                try:
                    return asking.result()
                except BusTimeout as error:
                    fell = renewed.done() or getattr(nc, "is_reconnecting", False) is True
                    if not fell or isinstance(error, nats_replicas.Refused):
                        raise
                    lost = error
                    await asyncio.wait({renewed}, timeout=max(0.0, ends - time.monotonic()))
                except (APIError, *away) as error:
                    if not isinstance(error, away) and getattr(error, "err_code", None) != OFFLINE:
                        raise
                    lost = error
                    await asyncio.sleep(PAUSE_S)
        finally:
            waiting.discard(renewed)
            if not waiting:
                _WAITING.pop(id(nc), None)
            if not asking.done():
                await _ended(asking)
        if refused() or time.monotonic() >= ends:
            raise lost


async def guarded[T](nc: Any, write: Callable[[], Awaitable[T]], refused: Callable[[], object] = lambda: None) -> T:
    """What write answers, which names the revision it expects, sent again as ask does.

    While its stream has no leader nobody takes the write, so that counts as offline. A later sending that is refused
    for its revision raises SentAgain: the first one may have been stored."""
    sent = 0

    async def send() -> T:
        nonlocal sent
        sent += 1
        return await write()

    try:
        return await ask(nc, send, refused, (NoRespondersError, NoStreamResponseError))
    except APIError as error:
        changed = isinstance(error, KeyWrongLastSequenceError) or getattr(error, "err_code", None) in CHANGED
        if sent > 1 and changed:
            raise SentAgain from error
        raise
