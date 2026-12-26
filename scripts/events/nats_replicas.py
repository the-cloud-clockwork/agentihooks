"""Creates the bus's JetStream streams at its replica count and raises existing streams in place, never lowering one."""

import asyncio
import sys
from dataclasses import replace

from nats.errors import Error as NatsError
from nats.js import JetStreamContext
from nats.js.api import StreamConfig, StreamInfo
from nats.js.errors import APIError

NAME_IN_USE = 10058
SEAL_S = 20


def held(info: StreamInfo) -> int:
    """Return the replica count a stream holds; a configuration without the field holds one."""
    return info.config.num_replicas or 1


async def raised(js: JetStreamContext, info: StreamInfo, replicas: int) -> StreamInfo:
    """Return the stream raised in place to the count when it holds fewer replicas, its data and settings kept."""
    if held(info) >= replicas:
        return info
    return await js.update_stream(config=replace(info.config, num_replicas=replicas))  # pyright: ignore[reportUnknownMemberType]


async def create(
    js: JetStreamContext, replicas: int, name: str, config: StreamConfig, new_replicas: int = 1
) -> StreamInfo:
    """Create the stream ``name`` from ``config`` at the higher of the two counts; an existing stream is raised to
    ``replicas`` only, or keeps a higher count it holds.

    Any other difference from the existing stream's configuration still fails with the server's name in use error.
    """
    asked = max(replicas, new_replicas)
    try:
        return await js.add_stream(config, name=name, num_replicas=asked)  # pyright: ignore[reportUnknownMemberType]
    except APIError as exc:
        if exc.err_code != NAME_IN_USE:
            raise
        info = await js.stream_info(name)
        if held(info) == asked:
            raise
    info = await raised(js, info, replicas)
    return await js.add_stream(config, name=name, num_replicas=held(info))  # pyright: ignore[reportUnknownMemberType]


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
