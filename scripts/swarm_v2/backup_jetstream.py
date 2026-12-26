"""JetStream part of the swarm backup: owned streams and KV buckets captured into the archive, restored into an empty
server and verified against their manifest."""

import asyncio
import base64
import hashlib
import json
import os
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import batched
from typing import Any, Protocol

import nats as nats_client
from nats.aio.client import Client
from nats.js import JetStreamContext, api
from nats.js.errors import APIError, NotFoundError

from hooks.memory import archive
from scripts.events.config import REPLICAS_ENV
from scripts.events.nats import auth_options  # pyright: ignore[reportUnknownVariableType]
from scripts.swarm_v2.backup import FAILED, PARTIAL, VERIFIED, Refused

FORMAT = "1.0"
PART = "jetstream"
OWNED = ("AGENTIHOOKS-", "AGENTIHOOKS_", "KV_")
BUCKET = "KV_"
CHUNK = 512
FILL = 1024
MORE = 100_000
TRIES = 6
GAP = "agentihooks-backup-gap"
EVERY = ">"
EXPECTATION = "Nats-Expected-"
KV_OPERATION = "KV-Operation"
REMOVED = ("DEL", "PURGE")
FACTS = ("first_seq", "last_seq", "messages", "digest", "keys")
NOT_EMPTY = "the restore target already holds an agentihooks stream; restore into an empty server or force it"
SHIFTED = "a restored message landed on another sequence than the captured one; the restore stopped"


type Tell = Callable[[str], None]


def _untold(step: str) -> None:
    del step


def _bus_replicas() -> int:
    return int(os.environ.get(REPLICAS_ENV) or 1)


class Store(Protocol):
    """Where a set's parts live, each under the digest of its content; `get` raises when a part is gone or altered."""

    def put(self, data: bytes) -> str: ...

    def get(self, digest: str) -> bytes: ...


@dataclass(frozen=True)
class Server:
    url: str
    credentials: str | None = None
    replicas: int = field(default_factory=_bus_replicas)
    inbox: str | None = None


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
    headers: dict[str, str] = message.headers or {}  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return {
        "seq": message.seq,
        "subject": message.subject,
        "headers": headers,
        "data": base64.b64encode(message.data or b"").decode(),
    }


def _name(info: api.StreamInfo) -> str:
    return str(info.config.name)


async def _session[T](server: Server, work: Callable[[_Bus], Awaitable[T]]) -> T:
    options: dict[str, Any] = auth_options(server.credentials)  # pyright: ignore[reportUnknownVariableType]
    if server.inbox:
        options["inbox_prefix"] = server.inbox
    connect = nats_client.connect  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    client = await connect(server.url, allow_reconnect=False, **options)
    try:
        return await work(_Bus(client, client.jetstream()))  # pyright: ignore[reportUnknownMemberType]
    finally:
        await client.close()


async def _listed[T](page: Callable[[int], Awaitable[list[T]]], name: Callable[[T], str]) -> list[T]:
    found: dict[str, T] = {}
    while fresh := {name(item): item for item in await page(len(found)) if name(item) not in found}:
        found.update(fresh)
    return list(found.values())


async def _streams(js: JetStreamContext) -> list[api.StreamInfo]:
    return await _listed(js.streams_info, _name)


async def _consumers(js: JetStreamContext, stream: str) -> list[dict[str, object]]:
    found = await _listed(partial(js.consumers_info, stream), lambda info: info.name)
    return [info.config.as_dict() for info in found if info.config.durable_name]


def _durables(consumers: list[dict[str, Any]]) -> list[str]:
    return sorted(str(consumer["durable_name"]) for consumer in consumers)


async def _records(js: JetStreamContext, stream: str, state: api.StreamState) -> AsyncIterator[dict[str, Any]]:
    sequence = state.first_seq
    for _ in range(state.messages):
        try:
            message = await _answered(partial(js.get_msg, stream, seq=sequence, subject=EVERY, next=True))
        except NotFoundError:
            return
        found = int(message.seq)  # pyright: ignore[reportArgumentType]
        if not sequence <= found <= state.last_seq:
            return
        yield _record(message)
        sequence = found + 1


async def _captured(js: JetStreamContext, store: Store, info: api.StreamInfo) -> dict[str, Any]:
    name, state = _name(info), info.state
    summary = _Summary(name.startswith(BUCKET))
    chunks: list[str] = []
    batch: list[dict[str, Any]] = []
    async for record in _records(js, name, state):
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


async def _answered[T](ask: Callable[[], Awaitable[T]]) -> T:
    """Ask a busy server again when a read is not answered in time; the last try raises."""
    for _ in range(TRIES - 1):
        try:
            return await ask()
        except TimeoutError:
            continue
    return await ask()


async def _whole(js: JetStreamContext, info: api.StreamInfo) -> list[dict[str, Any]]:
    """Read a stream to its end while others write to it, and keep as many records of a subject as the stream does, so
    one rewritten during the read counts once, as its newest."""
    kept = info.config.max_msgs_per_subject or 0
    held: defaultdict[str, deque[dict[str, Any]]] = defaultdict(lambda: deque(maxlen=kept if kept > 0 else None))
    sequence = max(1, info.state.first_seq)
    for _ in range(info.state.messages + MORE):
        try:
            message = await _answered(partial(js.get_msg, _name(info), seq=sequence, subject=EVERY, next=True))
        except NotFoundError:
            return sorted((record for records in held.values() for record in records), key=lambda record: record["seq"])
        record = _record(message)
        held[record["subject"]].append(record)
        sequence = record["seq"] + 1
    raise Refused(f"{_name(info)} never stood still")


async def _named(js: JetStreamContext, store: Store, name: str, tell: Tell) -> dict[str, Any]:
    """Copy one stream with the two calls a login that lists nothing may make, so its consumers stay out."""
    tell(f"reading {name}")
    try:
        info = await _answered(partial(js.stream_info, name))
    except NotFoundError:
        raise Refused(f"there is no stream {name}") from None
    records = await _whole(js, info)
    after = await _answered(partial(js.stream_info, name))
    if after.created != info.created or after.state.last_seq < info.state.last_seq:
        raise Refused(f"{name} went back while it was copied")
    tell(f"storing {len(records)} messages of {name}")
    summary = _Summary(name.startswith(BUCKET))
    for record in records:
        summary.add(record)
    last = max(info.state.last_seq, records[-1]["seq"] if records else 0)
    return {
        "config": info.config.as_dict(),
        "consumers": [],
        "first_seq": records[0]["seq"] if records else last and last + 1,
        "last_seq": last,
        "chunks": [store.put(_encoded(batch)) for batch in batched(records, CHUNK)],
        **summary.facts(),
    }


async def _capture(js: JetStreamContext, store: Store, now: float, names: Sequence[str] | None, tell: Tell) -> str:
    if names is None:
        streams = {_name(info): await _captured(js, store, info) for info in await _streams(js) if owned(_name(info))}
    else:
        streams = {name: await _named(js, store, name, tell) for name in names}
    manifest = {"format": FORMAT, "part": PART, "captured_at": now, "streams": streams, "buckets": _buckets(streams)}
    return store.put(_encoded(manifest))


def _landed(ack: api.PubAck, sequence: int) -> None:
    if ack.seq != sequence:
        raise Shifted(SHIFTED)


async def _published(js: JetStreamContext, record: dict[str, Any]) -> None:
    headers = canonical(record["headers"]) or None
    _landed(await js.publish(record["subject"], base64.b64decode(record["data"]), headers=headers), record["seq"])


async def _fill(bus: _Bus, gap: str, start: int, end: int) -> None:
    while start < end:
        stop = min(end, start + FILL)
        for _ in range(stop - start - 1):
            await bus.client.publish(gap)
        _landed(await bus.js.publish(gap), stop - 1)
        start = stop


async def _consumers_added(js: JetStreamContext, name: str, consumers: list[dict[str, Any]]) -> None:
    add_consumer = js.add_consumer  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    for consumer in consumers:
        await add_consumer(name, api.ConsumerConfig.from_response(consumer))


async def _restored(bus: _Bus, store: Store, name: str, entry: dict[str, Any], replicas: int) -> None:
    js = bus.js
    config = api.StreamConfig.from_response(entry["config"])
    gap = f"{GAP}.{name}"
    subjects = [*(config.subjects or []), gap]
    staging = replace(
        config, subjects=subjects, deny_purge=False, first_seq=entry["first_seq"], max_msgs=None, max_bytes=None
    )
    created = await js.add_stream(staging, num_replicas=replicas)  # pyright: ignore[reportUnknownMemberType]
    interest = config.retention == api.RetentionPolicy.INTEREST
    if interest:
        await _consumers_added(js, name, entry["consumers"])
    sequence = created.state.last_seq + 1
    for digest in entry["chunks"]:
        for record in json.loads(store.get(digest)):
            await _fill(bus, gap, sequence, record["seq"])
            await _published(js, record)
            sequence = record["seq"] + 1
    await _fill(bus, gap, sequence, entry["last_seq"] + 1)
    await js.purge_stream(name, subject=gap)
    await js.update_stream(replace(config, num_replicas=created.config.num_replicas))  # pyright: ignore[reportUnknownMemberType]
    if not interest:
        await _consumers_added(js, name, entry["consumers"])


async def _restore(bus: _Bus, store: Store, set_id: str, force: bool, replicas: int, tell: Tell) -> list[str]:
    manifest = json.loads(store.get(set_id))
    present = [_name(info) for info in await _streams(bus.js) if owned(_name(info))]
    if present and not force:
        raise Refused(NOT_EMPTY)
    for name in present:
        if name in manifest["streams"]:
            await bus.js.delete_stream(name)
    for name, entry in manifest["streams"].items():
        tell(f"restoring {name}")
        await _restored(bus, store, name, entry, replicas)
    return list(manifest["streams"])


async def _found(js: JetStreamContext, info: api.StreamInfo | None) -> dict[str, Any]:
    if info is None:
        return {}
    name, state = _name(info), info.state
    summary = _Summary(name.startswith(BUCKET))
    async for record in _records(js, name, state):
        summary.add(record)
    consumers = _durables(await _consumers(js, name))
    return {"first_seq": state.first_seq, "last_seq": state.last_seq, "consumers": consumers, **summary.facts()}


def _expected(entry: dict[str, Any]) -> dict[str, Any]:
    return {**{key: entry[key] for key in FACTS if key in entry}, "consumers": _durables(entry["consumers"])}


def _status(total: int, lost: dict[str, list[str]]) -> str:
    if not lost:
        return VERIFIED
    return PARTIAL if len(lost) < total else FAILED


async def _verify(js: JetStreamContext, store: Store, set_id: str, tell: Tell) -> dict[str, Any]:
    manifest = json.loads(store.get(set_id))
    present = {_name(info): info for info in await _streams(js)}
    lost: dict[str, list[str]] = {}
    for name, entry in manifest["streams"].items():
        tell(f"comparing {name}")
        expected, found = _expected(entry), await _found(js, present.get(name))
        differing = sorted(key for key in expected if found.get(key) != expected[key])
        if differing:
            lost[name] = differing
    return {"part": PART, "set_id": set_id, "status": _status(len(manifest["streams"]), lost), "lost": lost}


def capture(server: Server, store: Store, now: float, names: Sequence[str] | None = None, tell: Tell = _untold) -> str:
    """Capture every owned stream, or the named ones alone and without their consumers, into the archive with read only
    calls and return the digest of its manifest."""
    return asyncio.run(_session(server, lambda bus: _capture(bus.js, store, now, names, tell)))


def restore(store: Store, set_id: str, server: Server, force: bool = False, tell: Tell = _untold) -> list[str]:
    """Restore a captured set into an empty server at its replica count and return the names of the streams it
    recreated."""
    return asyncio.run(_session(server, lambda bus: _restore(bus, store, set_id, force, server.replicas, tell)))


def verify(store: Store, set_id: str, server: Server, tell: Tell = _untold) -> dict[str, Any]:
    """Compare a server with a captured manifest and report verified, partial or failed."""
    return asyncio.run(_session(server, lambda bus: _verify(bus.js, store, set_id, tell)))


def drill(store: Store, set_id: str, server: Server, force: bool = False, tell: Tell = _untold) -> dict[str, Any]:
    """Restore a captured set and verify it.

    A missing or altered chunk, a shifted sequence or a server refusal reports failed. A refused non empty target and
    an unreachable server raise and produce no report, as they say nothing about the set.
    """
    try:
        restore(store, set_id, server, force, tell)
    except (archive.EvidenceIntegrityError, Shifted, APIError) as error:
        return {"part": PART, "set_id": set_id, "status": FAILED, "error": str(error)}
    return verify(store, set_id, server, tell)
