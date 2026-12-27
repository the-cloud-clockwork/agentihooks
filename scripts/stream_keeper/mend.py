"""Writes back to a stream that leads again what its secured copies hold and it lacks, and reads it back.

Every copy of one stream is cut from the same row of records, so a record is known by its sequence: the newest record
of a subject is the one with the highest sequence in any copy. The copy that leads again held everything up to its
last sequence, the floor; a record of a subject above the floor was written after the stream came back and is left
alone, since it is newer than anything a copy holds. Nothing is deleted here: a record is written with the sequence
its subject must still show, so a write that lost a race changes nothing.
"""

import asyncio
import base64
import hashlib
import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from nats.aio.client import Client
from nats.errors import Error as NatsError

from scripts.stream_keeper.alone import Held

API_S = 10.0
EXPECTED = "Nats-Expected-Last-Subject-Sequence"
TTL = "Nats-TTL"
STEERS = ("Nats-Expected-", "Nats-Batch-")
WRONG_SEQUENCE = 10071
NOT_FOUND = 10037
AT_ONCE = 64


class Refused(Exception):
    """The servers refused a request or did not answer it."""


async def ask(
    client: Client, subject: str, body: Mapping[str, Any] | None = None, wait_s: float = API_S
) -> dict[str, Any]:
    """One answer of the JetStream API; an error in it is raised with its code."""
    try:
        answer = await client.request(f"$JS.API.{subject}", json.dumps(body or {}).encode(), timeout=wait_s)
    except (NatsError, OSError) as error:
        raise Refused(f"{subject}: {type(error).__name__}") from error
    found = json.loads(answer.data)
    if "error" in found:
        raise Refused(f"{subject}: {found['error']}")
    return found


@dataclass(frozen=True)
class Record:
    subject: str
    headers: dict[str, str]
    data: bytes

    @property
    def digest(self) -> str:
        """What tells two records apart: every header but the ones that steer a write, and the body."""
        kept = sorted((key, value) for key, value in self.headers.items() if key != TTL and not key.startswith(STEERS))
        return hashlib.sha256(json.dumps(kept).encode() + b"\0" + self.data).hexdigest()


def record(message: Mapping[str, Any]) -> Record:
    """A record as the API hands it out, its headers and body decoded."""
    headers = dict[str, str]()
    for line in base64.b64decode(message.get("hdrs", "")).decode().split("\r\n")[1:]:
        name, found, value = line.partition(":")
        if found:
            headers[name.strip()] = value.strip()
    return Record(message["subject"], headers, base64.b64decode(message.get("data", "")))


async def at(client: Client, stream: str, sequence: int) -> Record:
    return record((await ask(client, f"STREAM.MSG.GET.{stream}", {"seq": sequence}))["message"])


async def last(client: Client, stream: str, subject: str) -> Record | None:
    try:
        return record((await ask(client, f"STREAM.MSG.GET.{stream}", {"last_by_subj": subject}))["message"])
    except Refused as error:
        if gone(error):
            return None
        raise


def gone(error: Refused) -> bool:
    """Whether the servers refused because the record asked for is not there."""
    return f"'err_code': {NOT_FOUND}" in str(error)


async def put(client: Client, one: Record, expected: int) -> int:
    """Write the record if its subject still shows the sequence `expected`, 0 for none; the new sequence, or 0 when
    another write came first."""
    headers = {key: value for key, value in one.headers.items() if not key.startswith(STEERS)}
    try:
        answer = await client.request(one.subject, one.data, timeout=API_S, headers=headers | {EXPECTED: str(expected)})
    except (NatsError, OSError) as error:
        raise Refused(f"{one.subject}: {type(error).__name__}") from error
    found = json.loads(answer.data)
    if "error" in found:
        if found["error"].get("err_code") == WRONG_SEQUENCE:
            return 0
        raise Refused(f"{one.subject}: {found['error']}")
    return int(found["seq"])


def newest(copies: Mapping[str, Held]) -> dict[str, tuple[int, str]]:
    """For every subject its highest sequence in any copy, and the server whose copy holds it."""
    found = dict[str, tuple[int, str]]()
    for server in sorted(copies):
        for subject, sequence in copies[server].subjects.items():
            if sequence > found.get(subject, (0, ""))[0]:
                found[subject] = (sequence, server)
    return found


@dataclass(frozen=True)
class Floor:
    """`last` is the last sequence the leading copy held when it was secured, 0 for a stream that was made anew;
    `void` is the sequence below which a stream made anew holds nothing that counts."""

    last: int
    void: int = 0

    def newer(self, sequence: int) -> bool:
        """Whether a record of the live stream was written after the stream came back."""
        return sequence > self.last and sequence > self.void


def lacking(
    wanted: Mapping[str, tuple[int, str]], live: Held, floor: Floor, left: frozenset[str]
) -> dict[str, tuple[int, str, int]]:
    """The subjects whose newest record the live stream lacks: the sequence in a copy, that copy's server, and the
    sequence the subject shows in the live stream now. Subjects in `left` are not touched."""
    found = dict[str, tuple[int, str, int]]()
    for subject, (sequence, server) in wanted.items():
        shown = live.subjects.get(subject, 0)
        if subject not in left and not floor.newer(shown) and shown != sequence:
            found[subject] = (sequence, server, shown)
    return found


@dataclass
class Mended:
    """What a mending did: records written back with their digest and new sequence, and records another write came
    before."""

    written: dict[str, tuple[str, int]] = field(default_factory=dict)
    raced: list[str] = field(default_factory=list)
    lapsing: set[str] = field(default_factory=set)
    ended: set[str] = field(default_factory=set)


async def write_back(
    live: Client, readers: Mapping[str, Client], stream: str, lack: Mapping[str, tuple[int, str, int]]
) -> Mended:
    """Write every lacking record from the copy that holds it, in the order of their sequences. A record whose
    lifetime ended in its copy after the copy was listed is no longer there to read, and is not written."""
    done, order = Mended(), sorted(lack.items(), key=lambda item: item[1][0])

    async def one(subject: str, sequence: int, server: str, shown: int) -> None:
        try:
            held = await at(readers[server], stream, sequence)
        except Refused as error:
            if not gone(error):
                raise
            done.ended.add(subject)
            return
        if now := await put(live, held, shown):
            done.written[subject] = (held.digest, now)
            if TTL in held.headers:
                done.lapsing.add(subject)
        else:
            done.raced.append(subject)

    for start in range(0, len(order), AT_ONCE):
        await asyncio.gather(*(one(subject, *found) for subject, found in order[start : start + AT_ONCE]))
    return done


async def missing(
    live: Client,
    stream: str,
    wanted: Mapping[str, tuple[int, str]],
    now: Held,
    floor: Floor,
    done: Mended,
    left: frozenset[str],
) -> list[str]:
    """Read back: the subjects of the copies that the live stream does not hold as a copy held them. A subject is
    held when it shows the copy's sequence, when the record written back is read with the same headers and body, when
    a write after the stream came back replaced it, or when it was written back with a lifetime and has ended since.
    A record that had ended in its copy before it was read is not looked for. Subjects in `left` are not asked for."""
    lost = list[str]()
    for subject, (sequence, _) in sorted(wanted.items()):
        shown = now.subjects.get(subject, 0)
        if subject in left:
            continue
        if subject in done.written:
            digest, put_at = done.written[subject]
            read = await last(live, stream, subject) if shown == put_at else None
            ended = shown == 0 and subject in done.lapsing
            if (shown < put_at and not ended) or (read is not None and read.digest != digest):
                lost.append(subject)
        elif shown != sequence and not floor.newer(shown) and subject not in done.ended:
            lost.append(subject)
    return lost


async def newest_of(client: Client, stream: str, subject: str) -> tuple[int, str]:
    """The sequence the subject shows now and the digest of that record; 0 and no digest when it holds nothing."""
    try:
        found = (await ask(client, f"STREAM.MSG.GET.{stream}", {"last_by_subj": subject}))["message"]
    except Refused as error:
        if gone(error):
            return 0, ""
        raise
    return int(found["seq"]), record(found).digest


def owed(
    rows: Sequence[tuple[int, str]], shown: Mapping[str, int], raced: set[str], kept: bool, left: frozenset[str]
) -> list[tuple[int, str]]:
    """The records of the newest copy that a stream with a history lacks, by sequence and subject, in the order of
    their sequences: every record of a stream made anew, and of a kept stream the ones above what it shows of their
    subject, so also a record below the floor that the leading copy lost. Subjects in `left`, and the `raced` ones a
    write after the stream's return has reached, are not touched."""
    return [
        (sequence, subject)
        for sequence, subject in sorted(rows)
        if subject not in left and subject not in raced and not (kept and sequence <= shown.get(subject, 0))
    ]


@dataclass
class HistoryMended:
    """What writing back a stream with a history did: every record written, with its subject, new sequence, digest
    and whether it was written with a lifetime; how many records the stream was owed; and the subjects left alone
    since a write after the stream's return had reached them."""

    written: list[tuple[str, int, str, bool]] = field(default_factory=list)
    owed: int = 0
    raced: set[str] = field(default_factory=set)


async def put_next(live: Client, stream: str, one: Record, expected: int, again: tuple[int, float]) -> int:
    """Write the record as the next of its subject after the sequence `expected`, asking as many times as `again`
    names with its pause between; the new sequence, or 0 when another write reached the subject first. A put whose
    answer never came counts as written when the subject then shows that same record, and a subject whose newest
    record ended since takes the record after what it shows now."""
    tries, pause_s = again
    unanswered = False
    for left in range(tries - 1, -1, -1):
        try:
            now = await put(live, one, expected)
        except Refused:
            if not left:
                raise
            unanswered = True
            await asyncio.sleep(pause_s)
            continue
        if now:
            return now
        current, digest = await newest_of(live, stream, one.subject)
        if current > expected:
            return current if unanswered and digest == one.digest else 0
        expected = current
    raise Refused(f"{one.subject}: not written back after {tries} tries")


def waves(rows: Sequence[tuple[int, str]]) -> Iterator[list[tuple[int, str]]]:
    """The rows in their order, cut into waves of at most `AT_ONCE` that never hold two records of one subject."""
    wave, taken = list[tuple[int, str]](), set[str]()
    for sequence, subject in rows:
        if len(wave) == AT_ONCE or subject in taken:
            yield wave
            wave, taken = list[tuple[int, str]](), set[str]()
        wave.append((sequence, subject))
        taken.add(subject)
    if wave:
        yield wave


async def write_history(
    live: Client,
    copy: Client,
    stream: str,
    rows: Sequence[tuple[int, str]],
    held: Mapping[str, int],
    raced: set[str],
    again: tuple[int, float],
) -> HistoryMended:
    """Write back the records `rows` names, each read from the newest copy and sent by `put_next` as the next record
    of its subject after the sequence `held` shows of it. A record whose lifetime ended in the copy since it was
    listed is not written. A subject another write has reached is left alone from there on and added to `raced`.
    Sent in waves, so the order inside a subject is kept by its expected sequence and the order across subjects by
    the order they are asked for on the one connection."""
    done, last = HistoryMended(owed=len(rows), raced=raced), dict(held)

    async def one(sequence: int, subject: str) -> None:
        if subject in raced:
            return
        try:
            record = await at(copy, stream, sequence)
        except Refused as error:
            if gone(error):
                return
            raise
        if now := await put_next(live, stream, record, last.get(subject, 0), again):
            last[subject] = now
            done.written.append((subject, now, record.digest, TTL in record.headers))
        else:
            raced.add(subject)

    for wave in waves(rows):
        await asyncio.gather(*(one(sequence, subject) for sequence, subject in wave))
    return done


async def missing_history(client: Client, stream: str, done: HistoryMended) -> list[str]:
    """Read back every record written: its digest at its new sequence must match what was sent. A record that is
    not there is missing, unless it was written with a lifetime that may have ended since."""
    lost = list[str]()
    for subject, sequence, digest, lapsing in done.written:
        try:
            held = await at(client, stream, sequence)
        except Refused as error:
            if gone(error):
                if not lapsing:
                    lost.append(f"{subject}@{sequence}")
                continue
            raise
        if held.digest != digest:
            lost.append(f"{subject}@{sequence}")
    return lost
