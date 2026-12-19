import datetime
import functools
import hashlib
import json
import re
import secrets
import zlib
from collections.abc import Awaitable, Callable

from nats.aio.client import Client
from nats.js import JetStreamContext
from nats.js.api import PubAck
from nats.js.errors import NotFoundError

from scripts.events.bus import PayloadTooLarge

COMPRESSED = b"\x00agentihooks-state-zlib:"
PAGED = b"\x00agentihooks-state-pages:"
KV_HEADER_BUDGET = 1024
IDLE = datetime.timedelta(minutes=15)
STAGED = re.compile(r"_chunks\.([0-9a-f]{32}\.\d+\.[0-9a-f]{32})\.\d+")


def validate(client: Client, subject: str, data: bytes, headers: dict[str, str] | None = None) -> None:
    overhead = len("NATS/1.0\r\n\r\n".encode()) if headers else 0
    overhead += sum(len(f"{key}: {value}\r\n".encode()) for key, value in (headers or {}).items())
    size = len(data) + overhead
    if size > client.max_payload:
        raise PayloadTooLarge(f"{subject}: payload {size} exceeds server limit {client.max_payload}")


def fitted(
    client: Client, subject: str, data: bytes, refusal: Callable[[PayloadTooLarge], bytes] | None = None
) -> bytes:
    """A reply as it is when it fits the server limit, else in the compressed form state values take when that fits,
    else the refusal's answer to its PayloadTooLarge; with no refusal, or a refusal answer over the limit, it raises."""
    if len(data) <= client.max_payload:
        return data
    compact = COMPRESSED + zlib.compress(data)
    if len(compact) <= client.max_payload:
        return compact
    error = PayloadTooLarge(f"{subject}: payload {len(data)} exceeds server limit {client.max_payload}")
    if refusal is None:
        raise error
    answer = refusal(error)
    validate(client, subject, answer)
    return answer


def expanded(value: bytes) -> bytes:
    """A reply fitted in the compressed form, decompressed to the bytes its handler answered; any other as it is."""
    return zlib.decompress(value[len(COMPRESSED) :]) if value.startswith(COMPRESSED) else value


async def publish(js: JetStreamContext, subject: str, data: bytes, *, stream: str, headers: dict[str, str]) -> PubAck:
    validate(js._nc, subject, data, {**headers, "Nats-Expected-Stream": stream})
    return await js.publish(subject, data, stream=stream, headers=headers)


def scope(key: str, base: int) -> str:
    return f"{_owner(key)}.{base}"


def _owner(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:32]


async def encode(
    write: Callable[[str, bytes], Awaitable[None]], value: bytes, limit: int, scope: str, chunked: bool = True
) -> bytes:
    if limit < 128:
        raise ValueError("server payload budget is too small for state references")
    if len(value) <= limit and not value.startswith((COMPRESSED, PAGED)):
        return value
    value = COMPRESSED + zlib.compress(value)
    if len(value) <= limit:
        return value
    if not chunked:
        raise PayloadTooLarge(
            f"state value of {len(value)} compressed bytes exceeds {limit} and this store writes no pages"
        )
    token = f"{scope}.{secrets.token_hex(16)}"
    count = (len(value) + limit - 1) // limit
    for index in range(count):
        key = f"_chunks.{token}.{index}"
        await write(key, value[index * limit : (index + 1) * limit])
    return PAGED + json.dumps([token, count]).encode()


async def decode(read: Callable[[str], Awaitable[bytes]], value: bytes) -> bytes:
    if value.startswith(PAGED):
        token, count = json.loads(value[len(PAGED) :])
        chunks = [await read(f"_chunks.{token}.{index}") for index in range(count)]
        value = b"".join(chunks)
    if value.startswith(COMPRESSED):
        return zlib.decompress(value[len(COMPRESSED) :])
    return value


async def discard(js: JetStreamContext, stream: str, prefix: str, value: bytes) -> None:
    if value.startswith(PAGED):
        token, _ = json.loads(value[len(PAGED) :])
        await js.purge_stream(stream, subject=f"{prefix}_chunks.{token}.>")


async def reclaim(
    js: JetStreamContext,
    stream: str,
    prefix: str,
    key: str,
    history: Callable[[], Awaitable[list[bytes]]],
    below: int,
) -> None:
    pattern = f"{prefix}_chunks.{_owner(key)}."
    info = await js.stream_info(stream, subjects_filter=f"{pattern}>")
    stale: dict[str, list[str]] = {}
    for name in info.state.subjects or {}:
        base, nonce, _ = name[len(pattern) :].split(".")
        if int(base) < below:
            stale.setdefault(f"{_owner(key)}.{base}.{nonce}", []).append(name)
    if stale:
        for value in await history():
            if value.startswith(PAGED):
                stale.pop(json.loads(value[len(PAGED) :])[0], None)
    for names in stale.values():
        for name in names:
            await js.purge_stream(stream, subject=name)


async def reclaim_all(js: JetStreamContext, stream: str, prefix: str) -> None:
    info = await js.stream_info(stream, subjects_filter=f"{prefix}>")
    for name in info.state.subjects or {}:
        key = name[len(prefix) :]
        if STAGED.fullmatch(key):
            continue
        last = await js.get_last_msg(stream, name)
        await reclaim(js, stream, prefix, key, functools.partial(_single, last.data), last.seq)


async def _single(value: bytes | None) -> list[bytes]:
    return [value] if value else []


def due(last: datetime.datetime | None, now: datetime.datetime) -> datetime.datetime | None:
    return now if last is None or now - last >= IDLE else None


async def sweep(
    js: JetStreamContext,
    stream: str,
    prefix: str,
    history: Callable[[str], Awaitable[list[bytes]]],
    now: datetime.datetime,
) -> None:
    info = await js.stream_info(stream, subjects_filter=f"{prefix}>")
    groups: dict[str, list[str]] = {}
    keys: dict[str, str] = {}
    for name in info.state.subjects or {}:
        rest = name[len(prefix) :]
        if chunk := STAGED.fullmatch(rest):
            groups.setdefault(chunk[1], []).append(name)
        else:
            keys[_owner(rest)] = rest
    stale: dict[str, list[str]] = {}
    for token, names in groups.items():
        newest = max(names, key=lambda name: int(name.rsplit(".", 1)[1]))
        try:
            staged = await js.get_last_msg(stream, newest)
        except NotFoundError:
            continue
        if now - staged.time >= IDLE:
            stale[token] = names
    for owner in {token.split(".")[0] for token in stale} & keys.keys():
        for value in await history(keys[owner]):
            if value.startswith(PAGED):
                stale.pop(json.loads(value[len(PAGED) :])[0], None)
    for names in stale.values():
        for name in names:
            await js.purge_stream(stream, subject=name)
