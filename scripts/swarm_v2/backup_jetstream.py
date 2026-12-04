"""JetStream part of the swarm backup: owned streams and KV buckets captured into the archive, restored into an empty
server and verified against their manifest."""

import asyncio
import base64
import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, cast

import nats as nats_client
from nats.aio.client import Client
from nats.js import JetStreamContext, api
from nats.js.errors import APIError, NotFoundError

from hooks.memory import archive
from scripts.events.nats import auth_options  # pyright: ignore[reportUnknownVariableType]
from scripts.swarm_v2.backup import FAILED, PARTIAL, VERIFIED, Refused

FORMAT = "1.0"
PART = "jetstream"
OWNED = ("AGENTIHOOKS-", "AGENTIHOOKS_", "KV_")
BUCKET = "KV_"
CHUNK = 512
FILL = 1024
GAP = "agentihooks-backup-gap"
EVERY = ">"
EXPECTATION = "Nats-Expected-"
KV_OPERATION = "KV-Operation"
REMOVED = ("DEL", "PURGE")
FACTS = ("first_seq", "last_seq", "messages", "digest", "keys")
NOT_EMPTY = "the restore target already holds an agentihooks stream; restore into an empty server or force it"
SHIFTED = "a restored message landed on another sequence than the captured one; the restore stopped"


@dataclass(frozen=True)
class Server:
    url: str
    credentials: str | None = None
    replicas: int = 1


class Shifted(Exception):
    pass


@dataclass(frozen=True)
class _Bus:
    client: Client
    js: JetStreamContext


class _Summary:
    """Message count, content digest and live KV keys of one stream, read in sequence order."""

    def __init__(self, bucket: bool) -> None:
        self.messages = 0
        self._digest = hashlib.sha256()
        self._live: dict[str, bool] | None = {} if bucket else None

    def add(self, record: dict[str, Any]) -> None:
        self.messages += 1
        self._digest.update(_encoded({**record, "headers": canonical(record["headers"])}) + b"\n")
        if self._live is not None:
            self._live[record["subject"]] = record["headers"].get(KV_OPERATION) not in REMOVED

    def facts(self) -> dict[str, Any]:
        found: dict[str, Any] = {"messages": self.messages, "digest": self._digest.hexdigest()}
        if self._live is not None:
            found["keys"] = sum(self._live.values())
        return found


def owned(name: str) -> bool:
    """Return whether a stream belongs to agentihooks: its own streams and every KV bucket."""
    return name.startswith(OWNED)


def canonical(headers: dict[str, str]) -> dict[str, str]:
    """Return the headers a restore republishes and the digest covers, without the publish expectations."""
    return {key: value for key, value in headers.items() if not key.startswith(EXPECTATION)}


def _encoded(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _record(message: api.RawStreamMsg) -> dict[str, Any]:
    return {
        "seq": message.seq,
        "subject": message.subject,
        "headers": cast(dict[str, str], message.headers or {}),
        "data": base64.b64encode(message.data or b"").decode(),
    }


def _name(info: api.StreamInfo) -> str:
    return str(info.config.name)


async def _session[T](server: Server, work: Callable[[_Bus], Awaitable[T]]) -> T:
    options = cast(dict[str, Any], auth_options(server.credentials))
    connect = nats_client.connect  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    client = await connect(server.url, allow_reconnect=False, **options)
    try:
        return await work(_Bus(client, client.jetstream()))  # pyright: ignore[reportUnknownMemberType]
    finally:
        await client.close()


async def _streams(js: JetStreamContext) -> list[api.StreamInfo]:
    found: list[api.StreamInfo] = []
    while page := await js.streams_info(offset=len(found)):
        found.extend(page)
    return found


async def _consumers(js: JetStreamContext, stream: str) -> list[dict[str, object]]:
    found: list[api.ConsumerInfo] = []
    while page := await js.consumers_info(stream, offset=len(found)):
        found.extend(page)
    durable = sorted((info.config for info in found if info.config.durable_name), key=lambda c: str(c.durable_name))
    return [config.as_dict() for config in durable]


def _durables(consumers: list[dict[str, Any]]) -> list[str]:
    return [str(consumer["durable_name"]) for consumer in consumers]


async def _records(js: JetStreamContext, stream: str, first: int, last: int) -> AsyncIterator[dict[str, Any]]:
    sequence = first
    while 0 < sequence <= last:
        try:
            message = await js.get_msg(stream, seq=sequence, subject=EVERY, next=True)
        except NotFoundError:
            return
        found = cast(int, message.seq)
        if found > last:
            return
        yield _record(message)
        sequence = found + 1


async def _captured(js: JetStreamContext, store: archive.ObjectStore, info: api.StreamInfo) -> dict[str, Any]:
    name, state = _name(info), info.state
    summary = _Summary(name.startswith(BUCKET))
    chunks: list[str] = []
    batch: list[dict[str, Any]] = []
    async for record in _records(js, name, state.first_seq, state.last_seq):
        summary.add(record)
        batch.append(record)
        if len(batch) == CHUNK:
            chunks.append(store.put(_encoded(batch)))
            batch = []
    if batch:
        chunks.append(store.put(_encoded(batch)))
    return {
        "config": info.config.as_dict(),
        "consumers": await _consumers(js, name),
        "first_seq": state.first_seq,
        "last_seq": state.last_seq,
        "chunks": chunks,
        **summary.facts(),
    }


def _buckets(streams: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        name.removeprefix(BUCKET): {"stream": name, "keys": entry["keys"], "last_revision": entry["last_seq"]}
        for name, entry in streams.items()
        if name.startswith(BUCKET)
    }


async def _capture(js: JetStreamContext, store: archive.ObjectStore, now: float) -> str:
    streams = {_name(info): await _captured(js, store, info) for info in await _streams(js) if owned(_name(info))}
    manifest = {"format": FORMAT, "part": PART, "captured_at": now, "streams": streams, "buckets": _buckets(streams)}
    return store.put(_encoded(manifest))


async def _published(js: JetStreamContext, record: dict[str, Any]) -> None:
    headers = canonical(record["headers"]) or None
    ack = await js.publish(record["subject"], base64.b64decode(record["data"]), headers=headers)
    if ack.seq != record["seq"]:
        raise Shifted(SHIFTED)


async def _fill(bus: _Bus, gap: str, start: int, end: int) -> None:
    while start < end:
        stop = min(end, start + FILL)
        for _ in range(stop - start - 1):
            await bus.client.publish(gap)
        await _published(bus.js, {"subject": gap, "data": "", "headers": {}, "seq": stop - 1})
        start = stop


async def _restored(bus: _Bus, store: archive.ObjectStore, name: str, entry: dict[str, Any]) -> None:
    js = bus.js
    config = api.StreamConfig.from_response(entry["config"])
    gap = f"{GAP}.{name}"
    staging = replace(config, subjects=[*(config.subjects or []), gap], deny_purge=False, first_seq=entry["first_seq"])
    sequence = (await js.add_stream(staging)).state.last_seq + 1  # pyright: ignore[reportUnknownMemberType]
    for digest in entry["chunks"]:
        for record in json.loads(store.get(digest)):
            await _fill(bus, gap, sequence, record["seq"])
            await _published(js, record)
            sequence = record["seq"] + 1
    await _fill(bus, gap, sequence, entry["last_seq"] + 1)
    await js.purge_stream(name, subject=gap)
    await js.update_stream(replace(config, first_seq=entry["first_seq"]))  # pyright: ignore[reportUnknownMemberType]
    add_consumer = js.add_consumer  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    for consumer in entry["consumers"]:
        await add_consumer(name, api.ConsumerConfig.from_response(consumer))


async def _restore(bus: _Bus, store: archive.ObjectStore, set_id: str, force: bool) -> list[str]:
    manifest = json.loads(store.get(set_id))
    present = [_name(info) for info in await _streams(bus.js) if owned(_name(info))]
    if present and not force:
        raise Refused(NOT_EMPTY)
    for name in present:
        if name in manifest["streams"]:
            await bus.js.delete_stream(name)
    for name, entry in manifest["streams"].items():
        await _restored(bus, store, name, entry)
    return list(manifest["streams"])


async def _found(js: JetStreamContext, info: api.StreamInfo | None) -> dict[str, Any]:
    if info is None:
        return {}
    name, state = _name(info), info.state
    summary = _Summary(name.startswith(BUCKET))
    async for record in _records(js, name, state.first_seq, state.last_seq):
        summary.add(record)
    consumers = _durables(await _consumers(js, name))
    return {"first_seq": state.first_seq, "last_seq": state.last_seq, "consumers": consumers, **summary.facts()}


def _expected(entry: dict[str, Any]) -> dict[str, Any]:
    return {**{key: entry[key] for key in FACTS if key in entry}, "consumers": _durables(entry["consumers"])}


def _status(total: int, lost: dict[str, list[str]]) -> str:
    if not lost:
        return VERIFIED
    return PARTIAL if len(lost) < total else FAILED


async def _verify(js: JetStreamContext, store: archive.ObjectStore, set_id: str) -> dict[str, Any]:
    manifest = json.loads(store.get(set_id))
    present = {_name(info): info for info in await _streams(js)}
    lost: dict[str, list[str]] = {}
    for name, entry in manifest["streams"].items():
        expected, found = _expected(entry), await _found(js, present.get(name))
        differing = sorted(key for key in expected if found.get(key) != expected[key])
        if differing:
            lost[name] = differing
    return {"part": PART, "set_id": set_id, "status": _status(len(manifest["streams"]), lost), "lost": lost}


def capture(server: Server, store: archive.ObjectStore, now: float) -> str:
    """Capture every owned stream into the archive with read only calls and return the digest of its manifest."""
    return asyncio.run(_session(server, lambda bus: _capture(bus.js, store, now)))


def restore(store: archive.ObjectStore, set_id: str, server: Server, force: bool = False) -> list[str]:
    """Restore a captured set into an empty server and return the names of the streams it recreated."""
    return asyncio.run(_session(server, lambda bus: _restore(bus, store, set_id, force)))


def verify(store: archive.ObjectStore, set_id: str, server: Server) -> dict[str, Any]:
    """Compare a server with a captured manifest and report verified, partial or failed."""
    return asyncio.run(_session(server, lambda bus: _verify(bus.js, store, set_id)))


def drill(store: archive.ObjectStore, set_id: str, server: Server, force: bool = False) -> dict[str, Any]:
    """Restore a captured set and verify it.

    A missing or altered chunk, a shifted sequence or a server refusal reports failed. A refused non empty target and
    an unreachable server raise and produce no report, as they say nothing about the set.
    """
    try:
        restore(store, set_id, server, force)
    except (archive.EvidenceIntegrityError, Shifted, APIError) as error:
        return {"part": PART, "set_id": set_id, "status": FAILED, "error": str(error)}
    return verify(store, set_id, server)
