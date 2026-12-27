"""Removes the stored parts of large values that no kept revision names, from every state stream of the account.

Only the hub calls it, in a poll it holds a lease for, so two hubs never do it at once."""

import datetime
import json
import re
import sys
from collections.abc import Callable
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from nats.errors import Error as NatsError
from nats.js import JetStreamContext
from nats.js.api import StreamConfig
from nats.js.errors import NotFoundError

from . import nats_batch, nats_payload, nats_remove
from .nats_state import IMPORT_PENDING
from .subjects import PREFIX

if TYPE_CHECKING:
    from .nats import NatsBus

STATE = re.compile(rf"((?:\$KV\.[^.*>]+|{PREFIX}\.[^.*>]+\.state\.[^.*>]+)\.)>")


def sweep(bus: "NatsBus", may_go_on: Callable[[], bool]) -> None:
    """Sweep one stream after the other, asking may_go_on before each one and before each part that goes. A stream that
    fails is named and passed over."""
    js, run = bus._js, bus._loop.run  # pyright: ignore[reportPrivateUsage]
    streams: list[tuple[StreamConfig, str]] = run(_state_streams(js))
    for config, prefix in streams:
        if not may_go_on():
            return
        gone = 0
        try:
            stale: list[str] = run(_stale(js, config.name or "", prefix))
            for name in stale:
                if not may_go_on():
                    return
                run(_drop(js, config, prefix, name))
                gone += 1
        except (NatsError, OSError) as error:
            print(f"part sweep: {config.name} failed: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        finally:
            if gone:
                print(f"part sweep: {config.name} removed {gone} parts", flush=True)


async def _state_streams(js: JetStreamContext) -> list[tuple[StreamConfig, str]]:
    """The streams that hold state, each with what its keys' names begin with. One that is still imported may hold parts
    whose key is not there yet, so it is left out."""
    found: list[tuple[StreamConfig, str]] = []
    offset = 0
    while page := await js.streams_info(offset=offset):
        offset += len(page)
        for config in (info.config for info in page):
            state = STATE.fullmatch(next(iter(config.subjects or []), ""))
            if state and not (config.metadata or {}).get(IMPORT_PENDING):
                found.append((config, state[1]))
    return found


async def _stale(js: JetStreamContext, stream: str, prefix: str) -> list[str]:
    """The parts to remove. The names of all keys are asked for only when a group old enough to go names no key."""
    groups: dict[str, list[str]] = {}
    for name in await nats_batch.subjects_under(js, stream, f"{prefix}_chunks.>"):
        if part := nats_payload.STAGED.fullmatch(name.removeprefix(prefix)):
            groups.setdefault(part[1], []).append(name)
    idle: dict[str, str] = {}
    for token, names in groups.items():
        newest = await _newest(js, stream, names)
        if newest is not None and _old(newest):
            idle[token] = _key(newest, token)
    named: set[str] = set()
    for key in {key for key in idle.values() if key}:
        named |= await _held(js, stream, f"{prefix}{key}")
    if unnamed := {token.split(".")[0] for token, key in idle.items() if not key}:
        named |= await _named(js, stream, prefix, unnamed)
    return [name for token in idle if token not in named for name in groups[token]]


async def _newest(js: JetStreamContext, stream: str, names: list[str]) -> Any:
    """The last part of a group as the stream holds it, or None when a writer removed it meanwhile."""
    newest = max(names, key=lambda name: int(name.rsplit(".", 1)[1]))
    try:
        return await js.get_last_msg(stream, newest)
    except NotFoundError:
        return None


def _old(part: Any) -> bool:
    """Whether a part is old enough that no writer is still about to name its group."""
    return part.time is not None and datetime.datetime.now(datetime.UTC) - part.time >= nats_payload.IDLE


def _key(part: Any, token: str) -> str:
    """The key a part names, when that key is the one its group stands under; else empty, as for a part a build
    before the key header stored."""
    key = nats_payload.named_key(part.headers or {})
    return key if nats_payload.owner(key) == token.split(".")[0] else ""


async def _held(js: JetStreamContext, stream: str, subject: str) -> set[str]:
    """The groups of parts that the kept revisions of one key name."""
    values = await nats_payload.history(js, stream, subject)
    return {json.loads(value[len(nats_payload.PAGED) :])[0] for value in values if value.startswith(nats_payload.PAGED)}


async def _named(js: JetStreamContext, stream: str, prefix: str, owners: set[str]) -> set[str]:
    """The groups of parts that the kept revisions of these owners' keys name, found by the names of all keys."""
    named: set[str] = set()
    for name in await nats_batch.subjects_under(js, stream, f"{prefix}>"):
        if nats_payload.owner(name.removeprefix(prefix)) in owners:
            named |= await _held(js, stream, name)
    return named


async def _drop(js: JetStreamContext, config: StreamConfig, prefix: str, name: str) -> None:
    """Remove one part, or nothing when a write of its key did. The hub's login may purge its own buckets, which deny
    deletes, but no stream of a swarm; there it may delete a message."""
    stream = config.name or ""
    if config.deny_delete:
        await js.purge_stream(stream, subject=name)
        return
    with suppress(NotFoundError):
        if sequence := (await js.get_last_msg(stream, name)).seq:
            await nats_remove.remove(js, stream, sequence, prefix.split(".")[-2])
