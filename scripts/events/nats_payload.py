import datetime
import functools
import hashlib
import json
import re
import secrets
import urllib.parse
import zlib
from collections.abc import Awaitable, Callable
from typing import cast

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
KEY = "AgentiHooks-State-Key"
LAST_SUBJECT_SEQUENCE = "Nats-Expected-Last-Subject-Sequence"
LOST_CREATE = (10071, 10164)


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
    return f"{owner(key)}.{base}"


def owner(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def part_headers(key: str) -> dict[str, str]:
    """The headers of a stored part of a large value: it is stored once only, and it names the key it belongs to, in
    a form that holds any key in the plain letters a header takes."""
    return {LAST_SUBJECT_SEQUENCE: "0", KEY: urllib.parse.quote(key, safe="")}


def named_key(headers: dict[str, str]) -> str:
    """The key a stored part names; empty when it names none or holds another form than part_headers writes."""
    named = headers.get(KEY, "")
    return urllib.parse.unquote(named) if named.isascii() else ""


def room(max_payload: int, key: str) -> int:
    """The bytes one message of a value of key may hold: the server limit less the headers a stored part carries."""
    return max_payload - KV_HEADER_BUDGET - len(urllib.parse.quote(key, safe=""))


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


async def decode_bounded(read: Callable[[str], Awaitable[bytes]], value: bytes, max_bytes: int) -> bytes:
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("a positive payload byte limit is required")
    if len(value) > max_bytes:
        raise PayloadTooLarge(f"state value exceeds {max_bytes} bytes")
    if value.startswith(PAGED):
        value = await _bounded_pages(read, value[len(PAGED) :], max_bytes)
    if value.startswith(COMPRESSED):
        decoder = zlib.decompressobj()
        expanded_value = decoder.decompress(value[len(COMPRESSED) :], max_bytes + 1)
        if len(expanded_value) > max_bytes or decoder.unconsumed_tail:
            raise PayloadTooLarge(f"expanded state value exceeds {max_bytes} bytes")
        if not decoder.eof or decoder.unused_data:
            raise ValueError("invalid compressed state value")
        return expanded_value
    if value.startswith(PAGED):
        raise ValueError("nested state page manifest")
    return value


async def _bounded_pages(read: Callable[[str], Awaitable[bytes]], raw: bytes, max_bytes: int) -> bytes:
    manifest = json.loads(raw)
    if not isinstance(manifest, list):
        raise ValueError("invalid state page manifest")
    items = cast(list[object], manifest)
    if len(items) != 2:
        raise ValueError("invalid state page manifest")
    token, count = items
    if not isinstance(token, str) or len(token) != 32 or any(char not in "0123456789abcdef" for char in token):
        raise ValueError("invalid state page identity")
    if type(count) is not int or not 1 <= count <= 64:
        raise PayloadTooLarge("state value exceeds the 64 chunk limit")
    chunks: list[bytes] = []
    size = 0
    for index in range(count):
        chunk = await read(f"_chunks.{token}.{index}")
        size += len(chunk)
        if size > max_bytes:
            raise PayloadTooLarge(f"state value exceeds {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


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
    pattern = f"{prefix}_chunks.{owner(key)}."
    info = await js.stream_info(stream, subjects_filter=f"{pattern}>")
    stale: dict[str, list[str]] = {}
    for name in info.state.subjects or {}:
        base, nonce, _ = name[len(pattern) :].split(".")
        if int(base) < below:
            stale.setdefault(f"{owner(key)}.{base}.{nonce}", []).append(name)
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


async def history(js: JetStreamContext, stream: str, subject: str) -> list[bytes]:
    """The value of every revision of subject that the stream holds, the oldest first."""
    values: list[bytes] = []
    sequence = 1
    while True:
        try:
            message = await js.get_msg(stream, seq=sequence, subject=subject, next=True)
        except NotFoundError:
            return values
        values.append(message.data or b"")
        sequence = (message.seq or 0) + 1
