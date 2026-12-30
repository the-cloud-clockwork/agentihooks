"""Opens a secured copy of a stream with a lone message server and lists what it holds.

A lone server refuses a stream that asks for three copies, so the metadata of the COPY is rewritten to one copy, with
the checksum the server writes beside it. The stream's state file is left out of a copy: a state file older than the
blocks brings deleted records back, and without one the server reads every block and the marks of what was deleted.
The live folders of a server are never opened here, only copies.
"""

import asyncio
import hashlib
import json
import secrets
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nats.aio.client import Client
from nats.errors import Error as NatsError
from nats.errors import TimeoutError as NatsTimeout
from nats.js import JetStreamContext
from nats.js.api import DeliverPolicy
from nats.js.errors import NotFoundError

from scripts.stream_keeper.files import STATE_FILE, listing

WORD = (1 << 64) - 1
START = (
    (0xDBE6D5D5FE4CCE2F, 0xA4093822299F31D0, 0x13198A2E03707344, 0x243F6A8885A308D3),
    (0x3BD39E10CB0EF593, 0xC0ACF169B5F18A8C, 0xBE5466CF34E90C6C, 0x452821E638D01377),
)
LISTENS_S, QUIET_S = 30.0, 5.0
LIST_TRIES, LIST_AGAIN_S, LEVEL_S = 4, 1.0, 60.0
MOST_WAITING = 8 << 20
NO_MESSAGE = 10037
AGAIN = "list read again"
Said = Callable[[str, Mapping[str, Any]], None]


def half(value: int) -> int:
    return (value >> 32 | value << 32) & WORD


def low(a: int, b: int) -> int:
    """The even lane of the hash's byte shuffle of two words."""
    word = (((a & 0xFF000000) | (b & 0xFF00000000)) >> 24) | (((a & 0xFF0000000000) | (b & 0xFF000000000000)) >> 16)
    return word | (a & 0xFF0000) | ((a & 0xFF00) << 32) | ((b & 0xFF00000000000000) >> 8) | ((a << 56) & WORD)


def high(a: int, b: int) -> int:
    """The odd lane of the same shuffle."""
    word = (((b & 0xFF000000) | (a & 0xFF00000000)) >> 24) | (b & 0xFF0000) | ((b & 0xFF0000000000) >> 16)
    word |= ((b & 0xFF00) << 24) | ((a & 0xFF000000000000) >> 8) | ((b & 0xFF) << 48)
    return word | (a & 0xFF00000000000000)


class Highway:
    """HighwayHash with 64 bits, the checksum the server writes beside each metadata file."""

    def __init__(self, key: bytes) -> None:
        words = [int.from_bytes(key[at : at + 8], "little") for at in range(0, 32, 8)]
        self.m0, self.m1 = list(START[0]), list(START[1])
        self.v0 = [one ^ word for one, word in zip(self.m0, words, strict=True)]
        self.v1 = [one ^ half(word) for one, word in zip(self.m1, words, strict=True)]

    def update(self, lanes: list[int]) -> None:
        v0, v1, m0, m1 = self.v0, self.v1, self.m0, self.m1
        for i in range(4):
            v1[i] = (v1[i] + m0[i] + lanes[i]) & WORD
            m0[i] ^= (v1[i] & 0xFFFFFFFF) * (v0[i] >> 32)
            v0[i] = (v0[i] + m1[i]) & WORD
            m1[i] ^= (v0[i] & 0xFFFFFFFF) * (v1[i] >> 32)
        for into, out in ((v0, v1), (v1, v0)):
            for at in (0, 2):
                a, b = out[at], out[at + 1]
                into[at], into[at + 1] = (into[at] + low(a, b)) & WORD, (into[at + 1] + high(a, b)) & WORD

    def packet(self, data: bytes) -> None:
        self.update([int.from_bytes(data[at : at + 8], "little") for at in range(0, 32, 8)])

    def rest(self, data: bytes) -> None:
        size, tail = len(data), len(data) & 3
        self.v0 = [(one + (size << 32) + size) & WORD for one in self.v0]
        for i, one in enumerate(self.v1):
            parts = [one & 0xFFFFFFFF, one >> 32]
            parts = [((part << size) | (part >> (32 - size))) & 0xFFFFFFFF for part in parts]
            self.v1[i] = parts[0] | parts[1] << 32
        block, end = bytearray(32), size & ~3
        block[:end] = data[:end]
        if size & 16:
            block[28:32] = data[size - 4 : size]
        elif tail:
            block[16:19] = bytes((data[end], data[end + (tail >> 1)], data[end + tail - 1]))
        self.packet(bytes(block))

    def digest(self) -> bytes:
        for _ in range(4):
            self.update([half(self.v0[at]) for at in (2, 3, 0, 1)])
        return ((self.v0[0] + self.v1[0] + self.m0[0] + self.m1[0]) & WORD).to_bytes(8, "little")


def checksum(name: str, data: bytes) -> str:
    """The checksum of a metadata file of the stream or consumer `name`."""
    found = Highway(hashlib.sha256(name.encode()).digest())
    whole = len(data) & ~31
    for at in range(0, whole, 32):
        found.packet(data[at : at + 32])
    if len(data) > whole:
        found.rest(data[whole:])
    return found.digest().hex()


class NotACopy(Exception):
    """The folder does not hold what a server wrote: nothing in it was changed."""


class Short(NatsError):
    """A list ended before a record the stream itself holds, every time it was read."""


def stand_alone(store: Path) -> list[str]:
    """Give every stream and consumer under the store of a COPY one copy and drop its state file; the streams found.

    Every checksum is compared before anything is written, so a damaged copy is left as it is."""
    files = [(path, path.parent.name) for path in sorted(store.glob("*/streams/*/meta.inf"))]
    files += [
        (path, f"{path.parents[2].name}/{path.parent.name}")
        for path in sorted(store.glob("*/streams/*/obs/*/meta.inf"))
    ]
    if not files:
        raise NotACopy(f"no stream under {store}")
    for path, name in files:
        if checksum(name, path.read_bytes()) != path.with_name("meta.sum").read_text():
            raise NotACopy(f"{path}: the checksum does not match")
    for path, name in files:
        held = json.loads(path.read_bytes())
        if held.get("num_replicas", 0) > 1:
            held["num_replicas"] = 1
            data = json.dumps(held, separators=(",", ":")).encode()
            path.write_bytes(data)
            path.with_name("meta.sum").write_text(checksum(name, data))
    for state in store.glob(f"*/streams/*/msgs/{STATE_FILE}"):
        state.unlink()
    return sorted(path.parent.name for path, _ in files if path.parent.parent.name == "streams")


@dataclass(frozen=True)
class Held:
    """What one copy holds of a stream: its first and last sequence, the sequence of the record of every subject,
    and the stream's own count of messages, 0 when a caller builds one without it."""

    first: int
    last: int
    subjects: dict[str, int]
    messages: int = 0


@contextmanager
def opened(store: Path, binary: str, account: str = "$G") -> Generator[str]:
    """Run a lone server on the folder that holds a copy's `jetstream` and yield its url; the server ends with the
    block. `account` is the one account whose streams it serves when the copy is not of the default account."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = store / "alone.conf"
    word = secrets.token_urlsafe(24)
    login = {"user": "keeper", "password": word}
    users = {} if account == "$G" else {"accounts": {account: {"jetstream": True, "users": [login]}}}
    config.touch(mode=0o600)
    config.write_text(json.dumps({"listen": f"127.0.0.1:{port}", "jetstream": {"store_dir": str(store)}} | users))
    with (store / "alone.log").open("w") as log:
        process = subprocess.Popen([binary, "-c", str(config)], stdout=log, stderr=subprocess.STDOUT)
    try:
        stop = time.monotonic() + LISTENS_S
        while True:
            if process.poll() is not None:
                raise NotACopy(f"the lone server on {store} ended with {process.returncode}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if time.monotonic() > stop:
                    raise NotACopy(f"the lone server on {store} did not listen") from None
                time.sleep(0.05)
        config.unlink()
        yield f"nats://127.0.0.1:{port}" if account == "$G" else f"nats://keeper:{word}@127.0.0.1:{port}"
    finally:
        process.terminate()
        try:
            process.wait(30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(10)


async def held(client: Client, stream: str, said: Said | None = None) -> Held:
    """The record of every subject the stream holds, read without their bodies."""
    js = JetStreamContext(client, timeout=QUIET_S)
    state = (await js.stream_info(stream)).state
    last = await whole(js, stream, DeliverPolicy.LAST_PER_SUBJECT, state.last_seq, said) if state.messages else []
    return Held(state.first_seq, state.last_seq, {subject: sequence for sequence, subject in last}, state.messages)


async def rows(client: Client, stream: str, said: Said | None = None) -> list[tuple[int, str]]:
    """Every record the stream holds, its sequence and its subject, in the order of the sequences, read without
    their bodies."""
    js = JetStreamContext(client, timeout=QUIET_S)
    state = (await js.stream_info(stream)).state
    return await whole(js, stream, DeliverPolicy.ALL, state.last_seq, said) if state.messages else []


async def whole(
    js: JetStreamContext, stream: str, policy: DeliverPolicy, last: int, said: Said | None = None
) -> list[tuple[int, str]]:
    """The list of `listed`, read again while it ends before a record the stream held when it counted `last` as its
    last one. The servers put a reader on any copy of the stream, and a copy that has not taken the last writes ends
    the list early and counts nothing left. A short list is dropped before the next one is read, since one list can
    take most of the keeper's memory; a list that stays short is an error, never a shorter list. `said` hears of
    every list read again, with the record it ended at and the record the stream holds."""
    reached = above = 0
    for tries_left in range(LIST_TRIES - 1, -1, -1):
        found = await listed(js, stream, policy)
        reached = max((sequence for sequence, _ in found), default=0)
        above = 0 if reached >= last else await beyond(js, stream, reached)
        if not 0 < above <= last:
            return found
        del found
        if tries_left:
            if said is not None:
                said(AGAIN, {"ends": reached, "holds": above})
            await level(js, stream)
    raise Short(f"the list of {stream} ends at record {reached} and the stream holds record {above}")


async def level(js: JetStreamContext, stream: str) -> None:
    """Wait until no copy of the stream that is in sight is behind its leader, LEVEL_S at most: the servers may put
    the next reader on a copy still behind, and its list would end short again."""
    until = time.monotonic() + LEVEL_S
    while True:
        await asyncio.sleep(LIST_AGAIN_S)
        group = (await js.stream_info(stream)).cluster
        copies = (group.replicas if group else None) or []
        if all(one.current or one.offline for one in copies) or time.monotonic() >= until:
            return


async def beyond(js: JetStreamContext, stream: str, reached: int) -> int:
    """The sequence of the first record the stream itself holds above `reached`, 0 when it holds none: the server
    that leads the stream answers, whatever copy a reader was put on. Only its answer that no message was found
    counts as none; the one for a stream that is gone is passed on."""
    try:
        return (await js.get_msg(stream, seq=reached + 1, subject=">", next=True)).seq or 0
    except NotFoundError as none:
        if none.err_code != NO_MESSAGE:
            raise
        return 0


async def listed(js: JetStreamContext, stream: str, policy: DeliverPolicy) -> list[tuple[int, str]]:
    """The sequence and the subject of every record the policy names, in the order the server sends them; the
    records of one subject share one name, so a long list stays small."""
    found = list[tuple[int, str]]()
    reader = await js.subscribe(
        ">",
        stream=stream,
        ordered_consumer=True,
        deliver_policy=policy,
        headers_only=True,
        pending_msgs_limit=MOST_WAITING,
        pending_bytes_limit=MOST_WAITING * 1024,
    )
    try:
        while True:
            try:
                one = await reader.next_msg(timeout=QUIET_S)
            except NatsTimeout:
                if await all_sent(reader, len(found)):
                    break
                raise
            found.append((one.metadata.sequence.stream, sys.intern(one.subject)))
            if one.metadata.num_pending == 0:
                break
    finally:
        await reader.unsubscribe()
    return found


async def all_sent(reader: JetStreamContext.PushSubscription, read: int) -> bool:
    """Whether the server has nothing left to send and the list took all it sent. A record that ended before the
    server sent it was still counted as left by the record sent before it, and no record follows that one."""
    left = await reader.consumer_info()
    return left.num_pending == 0 and (left.delivered.consumer_seq if left.delivered else 0) == read


def secure(source: Path, into: Path, account: str, stream: str) -> Path:
    """Copy one stream of the store `source` into the folder `into` as a store of its own, ready to stand alone; a
    copy during which the server wrote to the stream is none."""
    folder = source / "jetstream" / account / "streams" / stream
    target = into / "jetstream" / account / "streams" / stream
    before = listing(folder)
    shutil.copytree(folder, target)
    if listing(folder) != before:
        raise NotACopy(f"the files of {stream} changed while they were copied")
    stand_alone(into / "jetstream")
    return into
