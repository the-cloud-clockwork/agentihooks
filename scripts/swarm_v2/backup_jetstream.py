"""JetStream part of the swarm backup: owned streams and KV buckets captured into the archive, restored into an empty
server and verified against their manifest."""

import asyncio
import base64
import hashlib
import json
import os
import sys
import tempfile
import time
from array import array
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import aclosing, suppress
from dataclasses import dataclass, field, replace
from functools import partial
from typing import IO, Any, Protocol

import nats as nats_client
from nats.aio.client import Client
from nats.js import JetStreamContext, api
from nats.js.errors import APIError, NoStreamResponseError, NotFoundError

from hooks.memory import archive
from scripts.events import nats_batch
from scripts.events.config import REPLICAS_ENV, BusConfig, copied_stores
from scripts.events.nats import (
    auth_options,  # pyright: ignore[reportUnknownVariableType]
    connection_name,
)
from scripts.events.subjects import state_store
from scripts.swarm_v2.backup import FAILED, PARTIAL, VERIFIED, Refused

FORMAT = "1.0"
PART = "jetstream"
OWNED = ("AGENTIHOOKS-", "AGENTIHOOKS_", "KV_")
BUCKET = "KV_"
CHUNK = 4096
CHUNK_BYTES = 16 << 20
FILL = 1024
WINDOW = 2048
SETTLE_S = 60.0
STAGING_S = 0.1
FORGET_S = 0.3
HEARD_S = 30.0
ASKED_S = 2.0
AGAIN_S = 0.05
MORE = 100_000
TRIES = 6
LAG_S = 2.0
GAP = "agentihooks-backup-gap"
EVERY = ">"
EXPECTATION = "Nats-Expected-"
KV_OPERATION = "KV-Operation"
REMOVED = ("DEL", "PURGE")
NO_PEERS = 10005
NO_CLUSTER = 10074
TOO_FEW_SERVERS = (NO_PEERS, NO_CLUSTER)
OTHER_STREAM = 10060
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


def _state(stream: api.StreamConfig) -> str:
    """The state store a stream holds, by the name the list of copied stores gives it, or an empty text."""
    name = stream.name or ""
    if name.startswith(BUCKET):
        return name.removeprefix(BUCKET)
    return next(filter(None, map(state_store, stream.subjects or [])), "")


@dataclass(frozen=True)
class Server:
    url: str
    credentials: str | None = None
    replicas: int = field(default_factory=_bus_replicas)
    inbox: str | None = None
    copied: frozenset[str] = field(default_factory=copied_stores)

    def counts(self, stream: api.StreamConfig) -> tuple[int, int]:
        """The replica count of every stream, and the one this stream is to be created at."""
        return BusConfig(replicas=self.replicas, copied=self.copied).counts(_state(stream))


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
        self._live: set[int] | None = set() if bucket else None

    def add(self, record: dict[str, Any]) -> None:
        self.messages += 1
        self._digest.update(_encoded({**record, "headers": canonical(record["headers"])}) + b"\n")
        if self._live is not None:
            removed = record["headers"].get(KV_OPERATION) in REMOVED
            (self._live.discard if removed else self._live.add)(hash(record["subject"]))

    def facts(self) -> dict[str, Any]:
        found: dict[str, Any] = {"messages": self.messages, "digest": self._digest.hexdigest()}
        if self._live is not None:
            found["keys"] = len(self._live)
        return found


def owned(name: str) -> bool:
    """Return whether a stream belongs to agentihooks: its own streams and every KV bucket."""
    return name.startswith(OWNED)


def canonical(headers: dict[str, str]) -> dict[str, str]:
    """Return the headers a restore republishes and the digest covers, without the publish expectations."""
    return {key: value for key, value in headers.items() if not key.startswith(EXPECTATION)}


def _encoded(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _entry(sequence: int, subject: str, headers: dict[str, str] | None, data: bytes | None) -> dict[str, Any]:
    encoded = base64.b64encode(data or b"").decode()
    return {"seq": sequence, "subject": subject, "headers": headers or {}, "data": encoded}


def _record(message: api.RawStreamMsg) -> dict[str, Any]:
    headers: dict[str, str] | None = message.headers  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return _entry(int(message.seq or 0), str(message.subject), headers, message.data)


def _name(info: api.StreamInfo) -> str:
    return str(info.config.name)


async def _session[T](server: Server, work: Callable[[_Bus], Awaitable[T]]) -> T:
    options: dict[str, Any] = auth_options(server.credentials)  # pyright: ignore[reportUnknownVariableType]
    if server.inbox:
        options["inbox_prefix"] = server.inbox
    connect = nats_client.connect  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    client = await connect(server.url, allow_reconnect=False, name=connection_name(), **options)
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


class _Spool:
    """The records of one stream in a file, as they were read while others wrote. Memory holds two numbers for each."""

    def __init__(self, file: IO[bytes], info: api.StreamInfo) -> None:
        self.file = file
        self.kept = info.config.max_msgs_per_subject or 0
        self.began = info.state.last_seq
        self.subjects, self.sequences = array("q"), array("Q")

    def add(self, record: dict[str, Any]) -> None:
        self.file.write(_encoded(record) + b"\n")
        self.subjects.append(hash(record["subject"]))
        self.sequences.append(record["seq"])

    def rewritten(self) -> set[int]:
        """The sequences a write during the read pushed out, as the stream keeps only its newest ones of a subject."""
        if self.kept <= 0:
            return set()
        written = zip(self.subjects, self.sequences)
        held: dict[int, list[int]] = {subject: [] for subject, sequence in written if sequence > self.began}
        for subject, sequence in zip(self.subjects, self.sequences):
            if subject in held:
                held[subject].append(sequence)
        return {sequence for sequences in held.values() for sequence in sequences[: -self.kept]}

    def records(self, gone: set[int]) -> Iterator[dict[str, Any]]:
        self.file.seek(0)
        return (record for record in map(json.loads, self.file) if record["seq"] not in gone)


def _parts(records: Iterator[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    """The records in runs of at most CHUNK, each ended by the record that brings its data to CHUNK_BYTES."""
    part, size = list[dict[str, Any]](), 0
    for record in records:
        part.append(record)
        size += len(record["data"])
        if len(part) == CHUNK or size >= CHUNK_BYTES:
            yield part
            part, size = [], 0
    if part:
        yield part


def _bulk(js: JetStreamContext, info: api.StreamInfo) -> bool:
    """Whether a stream can be read through a consumer: one that drops what was read is not touched by it."""
    return info.config.retention == api.RetentionPolicy.LIMITS and nats_batch.may_stream(js, _name(info))


async def _many(js: JetStreamContext, info: api.StreamInfo) -> AsyncIterator[dict[str, Any]]:
    """Every record that the server of one consumer holds; a consumer that falls silent is made again after its last
    message, and the last of TRIES without a message raises."""
    begin, silent = max(1, info.state.first_seq), 0
    while True:
        try:
            async with aclosing(nats_batch.messages_from(js, _name(info), begin)) as messages:
                async for message in messages:
                    begin, silent = message.metadata.sequence.stream + 1, 0
                    yield _entry(begin - 1, message.subject, message.headers, message.data)
            return
        except TimeoutError:
            silent += 1
            if silent == TRIES:
                raise


async def _filled(js: JetStreamContext, info: api.StreamInfo, spool: _Spool) -> None:
    """Read a stream to its end while others write to it. Its leader alone says that nothing is left, and it is asked for
    every message no reader gave, as with a login whose server refuses it one."""
    limit = info.state.messages + MORE
    if _bulk(js, info):
        with suppress(TimeoutError):
            async for record in _many(js, info):
                spool.add(record)
    while len(spool.sequences) < limit:
        sequence = spool.sequences[-1] + 1 if spool.sequences else max(1, info.state.first_seq)
        try:
            message = await _answered(partial(js.get_msg, _name(info), seq=sequence, subject=EVERY, next=True))
        except NotFoundError:
            return
        spool.add(_record(message))
    raise Refused(f"{_name(info)} never stood still")


def _counts(state: api.StreamState, stored: Sequence[int], end: int) -> tuple[int, int]:
    have = sum(sequence >= state.first_seq for sequence in stored)
    return have, max(0, state.messages - max(0, state.last_seq - end))


async def compared(
    js: JetStreamContext, name: str, state: api.StreamState, stored: Sequence[int], end: int
) -> tuple[int, int]:
    """How many of the stored messages lie in the stream as it is now, and how many it still holds of the range that
    ends with the sequence end, at least: each one after it is taken for held. All of them were there during the read, so
    a first number below the second is a short copy. It is counted twice before it is told, since the server that sent
    the messages may drop an old one before the leader. The records backup of the swarm calls this too."""
    have, held = _counts(state, stored, end)
    if have < held:
        await asyncio.sleep(LAG_S)
        have, held = _counts((await _answered(partial(js.stream_info, name))).state, stored, end)
    return have, held


async def _named(js: JetStreamContext, store: Store, name: str, tell: Tell) -> dict[str, Any]:
    """Copy one stream with the calls a login that lists nothing may make, so its consumers stay out."""
    tell(f"reading {name}")
    try:
        info = await _answered(partial(js.stream_info, name))
    except NotFoundError:
        raise Refused(f"there is no stream {name}") from None
    with await asyncio.to_thread(tempfile.TemporaryFile) as file:
        spool = _Spool(file, info)
        await _filled(js, info, spool)
        after = await _answered(partial(js.stream_info, name))
        if after.created != info.created or after.state.last_seq < info.state.last_seq:
            raise Refused(f"{name} went back while it was copied")
        gone = spool.rewritten()
        tell(f"storing {len(spool.sequences) - len(gone)} messages of {name}")
        summary, chunks, stored = _Summary(name.startswith(BUCKET)), list[str](), array("Q")
        first, last = 0, info.state.last_seq
        for batch in _parts(spool.records(gone)):
            for record in batch:
                summary.add(record)
                stored.append(record["seq"])
            first, last = first or batch[0]["seq"], max(last, batch[-1]["seq"])
            chunks.append(await asyncio.to_thread(store.put, _encoded(batch)))
    (have, held), count = await compared(js, name, after.state, stored, last), len(stored)
    if have < held:
        raise Refused(f"{name}: the copy holds {have} messages and the stream {held}")
    tell(f"counted {name}: {count} messages stored, the stream holds {held} of them and {count - held} ended since")
    return {
        "config": info.config.as_dict(),
        "consumers": [],
        "first_seq": first or last and last + 1,
        "last_seq": last,
        "chunks": chunks,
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


class _Flow:
    """Publishes under way to one stream, each with the sequence it must land on; at most WINDOW wait for an answer.
    Each is written to the connection before the next one starts, so they arrive in order. The client's own
    publish_async is not used: it never answers for a message the server refuses.

    The server drops a message whose id it saw in its last STAGING_S. An id that came again in the stream therefore
    waits FORGET_S after the answer to the one before it."""

    def __init__(self, bus: _Bus) -> None:
        self._bus = bus
        self._under_way: list[tuple[asyncio.Task[api.PubAck], int]] = []
        self._sent = 0
        self._ids: set[str] = set()
        self._answered: deque[tuple[float, set[str]]] = deque()

    async def settled(self) -> None:
        """Wait until every publish under way was answered with its sequence."""
        for ack, (_, sequence) in zip(await asyncio.gather(*(task for task, _ in self._under_way)), self._under_way):
            _landed(ack, sequence)
        self._under_way, self._sent = [], 0
        now = time.monotonic()
        self._answered.append((now, self._ids))
        self._ids = set()
        while now - self._answered[0][0] > FORGET_S:
            self._answered.popleft()

    async def _forgotten(self, name: str) -> None:
        if name in self._ids or any(name in ids for _, ids in self._answered):
            await self.settled()
            await asyncio.sleep(FORGET_S)
            self._answered.clear()
        self._ids.add(name)

    async def publish(self, subject: str, data: bytes, headers: dict[str, str] | None, sequence: int) -> None:
        if name := (headers or {}).get(api.Header.MSG_ID):
            await self._forgotten(name)
        sent = self._bus.js.publish(subject, data, timeout=SETTLE_S, headers=headers)
        self._under_way.append((asyncio.create_task(sent), sequence))
        await asyncio.sleep(0)
        self._sent += 1
        if self._sent >= WINDOW:
            await self.settled()

    async def fill(self, gap: str, start: int, end: int) -> None:
        """Take the sequences from start up to end with filler, the last of each FILL answered."""
        while start < end:
            stop = min(end, start + FILL)
            for _ in range(stop - start - 1):
                await self._bus.client.publish(gap)
            self._sent += stop - start - 1
            await self.publish(gap, b"", None, stop - 1)
            start = stop


async def _published(flow: _Flow, record: dict[str, Any]) -> None:
    headers = canonical(record["headers"]) or None
    await flow.publish(record["subject"], base64.b64decode(record["data"]), headers, record["seq"])


async def _consumers_added(js: JetStreamContext, name: str, consumers: list[dict[str, Any]]) -> None:
    add_consumer = js.add_consumer  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    for consumer in consumers:
        await add_consumer(name, api.ConsumerConfig.from_response(consumer))


async def _created(js: JetStreamContext, stream: api.StreamConfig, replicas: int, copies: int) -> api.StreamInfo:
    """Create a stream with ``copies``, or with ``replicas`` and a line that says so while fewer servers are up.

    The server gives a copy to one that is down only when too few others are up, and accepts the stream then. That
    stream, still empty, is deleted and created with ``replicas``."""
    if copies > replicas:
        try:
            created = await js.add_stream(stream, num_replicas=copies)  # pyright: ignore[reportUnknownMemberType]
        except APIError as error:
            if error.err_code not in TOO_FEW_SERVERS:
                raise
            reason = error.description
        else:
            peers = created.cluster.replicas if created.cluster else None
            if not any(peer.offline for peer in peers or []):
                return created
            await js.delete_stream(str(stream.name))
            reason = "a server that would hold a copy is down"
        print(f"restore: {stream.name} gets {replicas} instead of {copies} copies: {reason}", file=sys.stderr)
    return await js.add_stream(stream, num_replicas=replicas)  # pyright: ignore[reportUnknownMemberType]


async def _heard(js: JetStreamContext, subject: str) -> None:
    """Wait until the connected server passes a write to ``subject``, the last one of a new stream, on to its leader.

    The answer to a create can overtake the interest in the subjects, which arrives in their order. The write names
    another stream, so the leader refuses it and stores nothing."""
    stop = time.monotonic() + HEARD_S
    while True:
        try:
            await js.publish(subject, b"", timeout=ASKED_S, headers={api.Header.EXPECTED_STREAM: GAP})
        except (NoStreamResponseError, TimeoutError):
            if time.monotonic() >= stop:
                raise
            await asyncio.sleep(AGAIN_S)
            continue
        except APIError as error:
            if error.err_code != OTHER_STREAM:
                raise
        return


async def _restored(bus: _Bus, store: Store, name: str, entry: dict[str, Any], server: Server) -> None:
    js = bus.js
    config = api.StreamConfig.from_response(entry["config"])
    gap = f"{GAP}.{name}"
    subjects = [*(config.subjects or []), gap]
    staging = replace(
        config,
        subjects=subjects,
        deny_purge=False,
        first_seq=entry["first_seq"],
        max_msgs=None,
        max_bytes=None,
        duplicate_window=STAGING_S,
    )
    created = await _created(js, staging, *server.counts(config))
    await _heard(js, gap)
    interest = config.retention == api.RetentionPolicy.INTEREST
    if interest:
        await _consumers_added(js, name, entry["consumers"])
    flow, sequence = _Flow(bus), created.state.last_seq + 1
    for digest in entry["chunks"]:
        for record in json.loads(await asyncio.to_thread(store.get, digest)):
            await flow.fill(gap, sequence, record["seq"])
            await _published(flow, record)
            sequence = record["seq"] + 1
    await flow.fill(gap, sequence, entry["last_seq"] + 1)
    await flow.settled()
    await js.purge_stream(name, subject=gap)
    await js.update_stream(replace(config, num_replicas=created.config.num_replicas))  # pyright: ignore[reportUnknownMemberType]
    if not interest:
        await _consumers_added(js, name, entry["consumers"])


async def _restore(bus: _Bus, store: Store, set_id: str, force: bool, server: Server, tell: Tell) -> list[str]:
    manifest = json.loads(store.get(set_id))
    present = [_name(info) for info in await _streams(bus.js) if owned(_name(info))]
    if present and not force:
        raise Refused(NOT_EMPTY)
    for name in present:
        if name in manifest["streams"]:
            await bus.js.delete_stream(name)
    for name, entry in manifest["streams"].items():
        tell(f"restoring {name}")
        await _restored(bus, store, name, entry, server)
    return list(manifest["streams"])


async def _found(js: JetStreamContext, info: api.StreamInfo | None) -> dict[str, Any]:
    if info is None:
        return {}
    name, state = _name(info), info.state
    summary = _Summary(name.startswith(BUCKET))
    async for record in _many(js, info) if _bulk(js, info) else _records(js, name, state):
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
    """Restore a captured set into an empty server, its copied stores with COPIES copies when enough servers are up and
    every other stream at its replica count, and return the names of the streams it recreated."""
    return asyncio.run(_session(server, lambda bus: _restore(bus, store, set_id, force, server, tell)))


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
