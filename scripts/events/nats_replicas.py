"""Creates the bus's JetStream streams at its replica count and raises existing streams in place, never lowering one."""

import asyncio
import sys
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import Any

from nats.errors import Error as NatsError
from nats.errors import NoRespondersError
from nats.errors import TimeoutError as NoAnswer
from nats.js import JetStreamContext
from nats.js.api import Header, StreamConfig, StreamInfo
from nats.js.errors import APIError, NoStreamResponseError, NotFoundError

from .record_names import CHECKS

NAME_IN_USE = 10058
NO_PEERS = 10005
SEAL_S = 20
HEARD_S = 10.0
ASKED_S = 2.0
AGAIN_S = 0.002
ELSEWHERE = "elsewhere"


def held(info: StreamInfo) -> int:
    """Return the replica count a stream holds; a configuration without the field holds one."""
    return info.config.num_replicas or 1


async def raised(js: JetStreamContext, info: StreamInfo, replicas: int) -> StreamInfo:
    """Return the stream raised in place to the count when it holds fewer replicas, its data and settings kept."""
    if held(info) >= replicas:
        return info
    return await js.update_stream(config=replace(info.config, num_replicas=replicas))  # pyright: ignore[reportUnknownMemberType]


def _new(info: StreamInfo) -> bool:
    """Whether this create made the stream, or any process did within HEARD_S; only its maker is told did_create. The
    server's clock dates the stream, so a host whose clock runs HEARD_S ahead of it takes every other stream for old."""
    created = getattr(info, "created", None)
    return getattr(info, "did_create", None) is True or (
        isinstance(created, datetime) and datetime.now(UTC) - created < timedelta(seconds=HEARD_S)
    )


class Refused(NoAnswer):
    """A request without an answer because the server refused this login its subject."""


def _peer_offline(error: APIError) -> bool:
    """Whether a placement was refused for a server the cluster has no numbers of, as for a moment after its route is
    renewed; too few servers for the copies is refused under the same code and stays refused."""
    return error.err_code == NO_PEERS and "peer offline" in (error.description or "")


def opening[**P, T](ask: Callable[P, Awaitable[T]]) -> Callable[P, Coroutine[Any, Any, T]]:
    @wraps(ask)
    async def opened(*args: P.args, **kwargs: P.kwargs) -> T:
        async with asyncio.timeout(HEARD_S + ASKED_S):
            while True:
                try:
                    return await ask(*args, **kwargs)
                except Refused:
                    raise
                except (TimeoutError, NoRespondersError, APIError) as error:
                    if isinstance(error, APIError) and error.code != 503 and not _peer_offline(error):
                        raise
                    await asyncio.sleep(AGAIN_S)

    return opened


async def heard(js: JetStreamContext, info: StreamInfo) -> StreamInfo:
    """Return the stream, a new one of a cluster only once the connected server passes a write on to its leader, or
    once HEARD_S and the ask then under way are over.

    The answer to a create can overtake the interest in the subjects, which arrives in their order, and a write in that
    gap is refused. The write asked with names another stream, so the leader refuses it and stores nothing. A login that
    may not write the subject gets no answer, which ends the wait."""
    if not _new(info) or info.cluster is None or not info.config.subjects:
        return info
    subject = info.config.subjects[-1].replace("*", "heard").replace(">", f"{CHECKS}.heard")
    stop = time.monotonic() + HEARD_S
    while time.monotonic() < stop:
        try:
            await js.publish(subject, b"", timeout=ASKED_S, headers={Header.EXPECTED_STREAM: ELSEWHERE})
        except NoStreamResponseError:
            await asyncio.sleep(AGAIN_S)
            continue
        except (APIError, TimeoutError):
            pass
        break
    return info


async def found(js: JetStreamContext, name: str) -> StreamInfo:
    """Look the stream up; the error of a missing one names it, which the server's answer does not."""
    try:
        return await js.stream_info(name)
    except NotFoundError as error:
        raise NotFoundError(
            code=error.code, description=f"stream {name} not found", err_code=error.err_code, stream=name
        ) from error


@opening
async def ready(js: JetStreamContext, name: str) -> StreamInfo:
    return await heard(js, await found(js, name))


@opening
async def create(
    js: JetStreamContext,
    replicas: int,
    name: str,
    config: StreamConfig,
    new_replicas: int = 1,
    *,
    keep_age: bool = False,
) -> StreamInfo:
    """Create the stream ``name`` from ``config`` at the higher of the two counts; an existing stream is raised to
    ``replicas`` only, or keeps a higher count it holds.

    With keep_age, the existing age is kept too. Every other difference still fails with the server's name in use error.
    """
    asked = max(replicas, new_replicas)
    try:
        made = await js.add_stream(config, name=name, num_replicas=asked)  # pyright: ignore[reportUnknownMemberType]
        return await heard(js, made)
    except APIError as exc:
        if exc.err_code != NAME_IN_USE:
            raise
        info = await js.stream_info(name)
        if held(info) == asked and not keep_age:
            raise
        if keep_age:
            config = replace(config, max_age=info.config.max_age)
    info = await raised(js, info, replicas)
    kept = await js.add_stream(config, name=name, num_replicas=held(info))  # pyright: ignore[reportUnknownMemberType]
    return await heard(js, kept)


async def raise_all(js: JetStreamContext, replicas: int) -> None:
    """Raise every stream of the account holding fewer replicas than the count, in place; at one replica no stream
    holds fewer, so the account is not listed.

    A stream electing its leader is missing from a listing, so it waits for the next provisioning bus to start.
    """
    if replicas <= 1:
        return
    offset = 0
    while page := await js.streams_info(offset=offset):
        for info in page:
            await raised(js, info, replicas)
        offset += len(page)


async def sealed(js: JetStreamContext, info: StreamInfo) -> StreamInfo:
    """Return the stream refusing rollups, its data and other settings kept. One that cannot be changed is named and
    returned as it is, so the process that opens it still starts."""
    if not info.config.allow_rollup_hdrs:
        return info
    try:
        return await js.update_stream(config=replace(info.config, allow_rollup_hdrs=False))  # pyright: ignore[reportUnknownMemberType]
    except NatsError as error:
        print(f"nats: {info.config.name} still accepts rollups ({type(error).__name__})", file=sys.stderr)
        return info


async def rollup_buckets(js: JetStreamContext) -> list[StreamInfo]:
    """Every key value bucket of the account that accepts rollups, through which one writer can empty it."""
    found: list[StreamInfo] = []
    offset = 0
    while page := await js.streams_info(offset=offset):
        found += [info for info in page if (info.config.name or "").startswith("KV_") and info.config.allow_rollup_hdrs]
        offset += len(page)
    return found


async def seal_all(js: JetStreamContext) -> None:
    """Make every bucket of the account refuse rollups, each from its settings read just before, so a change another
    process made since the listing stays. It never fails or holds up the process that starts."""
    try:
        async with asyncio.timeout(SEAL_S):
            for info in await rollup_buckets(js):
                await sealed(js, await js.stream_info(info.config.name or ""))
    except (NatsError, TimeoutError) as error:
        print(f"nats: not every bucket was checked for rollups ({type(error).__name__})", file=sys.stderr)
