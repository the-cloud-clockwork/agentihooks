"""Records of one JetStream key value bucket that several keys of change in one transaction.

A step reads records, stages writes and commits them as one atomic batch (nats-server 2.12). Every record the step read,
written or not, must still be at the revision it read, or nothing is stored and the step runs again on fresh reads. It
is what WATCH, MULTI and EXEC are on Redis.
"""

import asyncio
import json
import logging
import math
import re
import secrets
import time
import zlib
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import batched
from typing import Any, Protocol

from nats.errors import Error as NatsError
from nats.errors import TimeoutError as BusTimeout
from nats.js import api
from nats.js.errors import APIError

from scripts.events import nats_again, nats_batch, nats_payload, nats_replicas, nkey
from scripts.events.bus import StateConflict, StateRefused
from scripts.events.nats import publishes
from scripts.events.nats_names import allows, publish_rights
from scripts.events.record_names import CHECKS, token
from scripts.inbox import record_waits, store_calls
from scripts.swarm import hook_process

ATTEMPTS = 8
BATCH_LIMIT = 1000
GATE = "_gate"
TOGETHER = 500
NAMED = 8
LISTED = 400
ANSWER_BYTES = 8 * 1024 * 1024
ANSWERS = 3
FEW_BYTES = 1024 * 1024
ROOM = 12
PAGE = 10_000
REPEATS = 5
REPEAT_S = 0.3
LAGS = 64
LAG_S = 0.01
UP_TO, SEQUENCE, SUBJECT, LEFT = "Nats-UpTo-Sequence", "Nats-Sequence", "Nats-Subject", "Nats-Num-Pending"
BEFORE = "Nats-Last-Sequence"
END_OF_BATCH = "204"
COMMIT_S = 5.0
DROPPED_LIFE_S = 3600
MARK_LIFE_S = 60
CLOCK_S = 60.0
JUMP_S = 1.0
STEP = "AgentiHooks-Step"
STEPS_KEPT = 16
WRITTEN = "AgentiHooks-Written"
LAST = "Nats-Expected-Last-Subject-Sequence"
LAST_OF = "Nats-Expected-Last-Subject-Sequence-Subject"
LIFE = "Nats-TTL"
OPERATION = "KV-Operation"
DELETE = "DEL"
CHANGED = frozenset({10071, 10164})
INCOMPLETE = 10176
BOOT_CLOCK = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
ESCAPED = re.compile(rb"=([0-9A-F]{2})")

Message = tuple[str, bytes, dict[str, str]]


@dataclass(frozen=True)
class Record:
    """value is None when no record is held; revision is then what a write must still find there. steps names the last
    steps that wrote it, the newest first."""

    value: bytes | None
    revision: int
    steps: tuple[str, ...] = field(default=(), compare=False)


class Few(list[str]):
    """The subjects of one page of a plain read. Its answer ends at FEW_BYTES and takes one of the ROOM places a
    connection has, so more of them are under way at once than answers of ANSWER_BYTES."""


class TooLarge(ValueError):
    """One step changes more records than one atomic batch may hold."""


@dataclass(frozen=True)
class Write:
    value: bytes | None
    life_s: int = 0
    notes: Mapping[str, str] = field(default_factory=dict[str, str])


class RecordReader(Protocol):
    def get(self, key: str) -> Record: ...

    def many(self, keys: list[str]) -> dict[str, Record]: ...

    def at_once(self, keys: list[str]) -> tuple[dict[str, Record], bool]: ...

    def below(self, root: str, beside: str = "", revision: int = 0) -> dict[str, Record]: ...

    def since(self, root: str, after: int, revision: int) -> dict[str, Record] | None: ...

    def now_ms(self) -> int: ...

    def notes(self, root: str) -> dict[str, dict[str, str]]: ...

    def verify(self, step: "Step", keys: list[str]) -> None: ...

    def commit(self, step: "Step") -> None: ...


@dataclass
class Step:
    records: RecordReader
    read: dict[str, Record] = field(default_factory=dict[str, Record])
    writes: dict[str, Write] = field(default_factory=dict[str, Write])
    unchecked: dict[str, Write] = field(default_factory=dict[str, Write])
    fresh: dict[str, Write] = field(default_factory=dict[str, Write])
    split: bool = False
    moments: int = 0

    def prefetch(self, keys: Iterable[str]) -> None:
        """Read keys together; one that was read before keeps what was read first."""
        if wanted := [key for key in dict.fromkeys(keys) if key not in self.read]:
            found, one = self.records.at_once(wanted)
            self.read.update(found)
            self.moments += 1 if one else len(wanted)

    def parts(self, names: list[str]) -> dict[str, bytes]:
        """Records read beside the checked one that names them; split says a reader has to check that one again."""
        self.split = True
        return {name: found.value for name, found in self.records.many(names).items() if found.value is not None}

    def parts_under(self, root: str, beside: str) -> dict[str, bytes]:
        self.split = True
        found = self.records.below(root, beside, self.read[beside].revision)
        return {name: held.value for name, held in found.items() if held.value is not None}

    def put_part(self, name: str, value: bytes | None, fresh: bool) -> None:
        """Stage a record that is only written together with the checked record that names it."""
        life_s = 0 if value is not None else DROPPED_LIFE_S
        written_at = {WRITTEN: str(self.records.now_ms())}
        (self.fresh if fresh else self.unchecked)[name] = Write(value, life_s, written_at)

    def get(self, key: str) -> bytes | None:
        """The record as this step sees it: its own staged write, else what it read first."""
        if key in self.writes:
            return self.writes[key].value
        if key not in self.read:
            self.read[key] = self.records.get(key)
            self.moments += 1
        return self.read[key].value

    def put(self, key: str, value: bytes, life_s: int = 0, notes: Mapping[str, str] | None = None) -> None:
        """Stage a record; with life_s the server removes it that many seconds after the commit. notes are headers."""
        self.get(key)
        self.writes[key] = Write(value, life_s, notes or {})

    def drop(self, key: str) -> None:
        if self.get(key) is not None:
            self.writes[key] = Write(None, DROPPED_LIFE_S)


def _steps(found: Any) -> tuple[str, ...]:
    headers: dict[str, str] = found.headers or {}
    return tuple(headers.get(STEP, "").split())


def _record(found: Any) -> Record:
    if found is None:
        return Record(None, 0)
    headers: dict[str, str] = found.headers or {}
    dropped = headers.get(OPERATION)
    value = None if dropped else nats_payload.expanded(found.data or b"")
    return Record(value, int(found.seq), _steps(found))


def boot_s() -> float:
    """Seconds since the host started, the ones it slept included, which time.monotonic leaves out."""
    return time.clock_gettime(BOOT_CLOCK)


@dataclass(frozen=True)
class Moment:
    """When something was read, on the boot clock and as the wall clock's distance from it. On WSL2 the boot clock leaves
    out what the host slept too, and only that distance shows it."""

    boot_s: float = float("-inf")
    apart_s: float = 0.0

    @classmethod
    def now(cls) -> "Moment":
        now = boot_s()
        return cls(now, time.time() - now)

    def within(self, seconds: float) -> bool:
        """Whether at most seconds passed since on the boot clock and the wall clock did not jump meanwhile."""
        now = Moment.now()
        return now.boot_s - self.boot_s <= seconds and abs(now.apart_s - self.apart_s) <= JUMP_S


def key_of(*parts: str) -> str:
    return ".".join(token(part) for part in parts)


def parts_of(key: str) -> list[str]:
    def plain(part: str) -> str:
        return ESCAPED.sub(lambda found: bytes([int(found.group(1), 16)]), part.encode()).decode()

    return ["" if part == "=" else plain(part) for part in key.split(".")]


class Records:
    def __init__(self, bus: Any, bucket: str, run: Callable[[Any], Any] | None = None, believed_s: float = 0.0) -> None:
        """With believed_s, what the stream's leader says about its last sequence is believed that long, and within it
        every read, of one key too, is a direct answer of a server that holds at least what this reader needs:
        that sequence, the one a later answer named or the one of this reader's own write. A login that may not ask for
        direct answers reads from the leader whatever believed_s says."""
        self._bus = bus
        self._run_call = run
        self.bucket = bucket
        self._stream = f"KV_{bucket}"
        self._prefix = f"$KV.{bucket}."
        self._clock = (0.0, Moment())
        self._api = nkey.api_name(bus._config.credentials)
        self._direct = publishes(bus._config.credentials, f"{self._api}.DIRECT.GET.{self._stream}")
        self._info_subject = f"{self._api}.STREAM.INFO.{self._stream}"
        self._readable = publishes(bus._config.credentials, self._info_subject)
        self._rights = publish_rights(bus._config.credentials)
        self._consumers = self._api == nkey.DEFAULT_API
        self._believed_s = believed_s if self._direct else 0.0
        self._needed, self._asked_at = -1, -math.inf
        self._ready_for_writes = False
        self.on_stored: Callable[[list[str]], object] | None = None

    @property
    def _by_consumer(self) -> bool:
        """Whether records are listed by a consumer, which only a login without direct answers does: for a consumer with
        several filters the server searches the rest of a large stream in one hold of its lock."""
        return self._consumers and not self._direct

    @property
    def bus(self) -> Any:
        return self._bus

    def provision(self, replicas: int = 1) -> None:
        config = api.StreamConfig(
            name=self._stream,
            subjects=[f"{self._prefix}>"],
            max_msgs_per_subject=1,
            discard=api.DiscardPolicy.NEW,
            deny_delete=True,
            allow_atomic=True,
            allow_direct=True,
            allow_msg_ttl=True,
        )
        self._run(nats_replicas.create(self._bus._js, replicas, self._stream, config))
        self._ready_for_writes = True

    def _run(self, call: Any) -> Any:
        since = time.monotonic()
        try:
            with store_calls.request():
                return record_waits.run(call, self._run_call or self._bus._loop.run)
        except BusTimeout as error:
            self._name_refusal(since, error)
            raise

    def _name_refusal(self, since: float, error: Exception) -> None:
        """Raise the right this login was refused since then, if it was, in place of error, which only shows that a
        message had no answer or that a batch lacks one."""
        if refusal := self._bus._refusals.naming(self.bucket, since):
            raise StateRefused(refusal) from error

    def get(self, key: str) -> Record:
        """The record as the stream's leader holds it."""
        return self.many([key])[key]

    def many(self, keys: list[str]) -> dict[str, Record]:
        """Each of keys as the stream's leader holds it, NAMED of them in one request. A server answers a request inside
        one hold of the stream and loads the block of each record it names there, so every other read and write of the
        stream waits that long."""
        if not keys:
            return {}
        found: list[Any] = self._run(self._last_all(keys))[0]
        return {key: _record(last) for key, last in zip(keys, found)}

    def at_once(self, keys: list[str]) -> tuple[dict[str, Record], bool]:
        """Each of keys as the stream's leader holds it, and whether all are of one moment. One key comes from the
        leader, more of them in one answer of a server that holds everything the leader held when this began. No write
        lands within one such answer, not even a part of a step."""
        found, one = self._run(self._last_all(keys, TOGETHER))
        return {key: _record(last) for key, last in zip(keys, found)}, one

    async def _last_all(self, keys: list[str], named: int = NAMED) -> tuple[list[Any], bool]:
        """A page of named keys goes in one request. The gate is asked for with every page, because an answer that holds
        nothing does not say how far its server is. What an answer had no room for is asked for again. A login that may
        not ask for such an answer reads key by key, so not of one moment. One key is asked of the leader, unless the
        leader is believed for a while. One read has no more pages in line than a connection answers at once, so a
        read that comes later waits for a few of them and not for all. The first page that fails ends the others."""
        if not self._direct or (len(keys) <= 1 and not self._believed_s):
            return await self._from_leader(keys), len(keys) <= 1

        leader = asyncio.ensure_future(self._newest())
        line = asyncio.Semaphore(ROOM if named <= NAMED else ANSWERS)

        async def answer(page: list[str]) -> tuple[dict[str, nats_batch.Last], int, int]:
            subjects = [*{self._prefix + key: None for key in (*page, GATE)}]
            async with line:
                return await self._caught_up(Few(subjects) if named <= NAMED else subjects, leader)

        pages = [[*page] for page in batched(keys, named)]
        reads = [asyncio.ensure_future(answer(page)) for page in pages]
        try:
            newest, answers = await asyncio.gather(leader, asyncio.gather(*reads))
        finally:
            for read in reads:
                read.cancel()
        found: dict[str, Any] = {}
        one = len(pages) == 1
        for page, (held, upto, left) in zip(pages, answers):
            asked = page
            if upto >= newest:
                found |= {key: held.get(self._prefix + key) for key in page}
                asked = [key for key in page if found[key] is None] if left else []
            if asked:
                one = False
                again = (await self._last_all(asked, named))[0] if upto >= newest else await self._from_leader(asked)
                found |= dict(zip(asked, again))
        return [found[key] for key in keys], one

    async def _from_leader(self, keys: list[str]) -> list[nats_batch.Last | None]:
        """The last message of each key as the stream's leader holds it, one request a key."""
        with record_waits.part("leader_reply"):
            return await nats_batch.one_by_one(self._bus._js, self._stream, [self._prefix + key for key in keys])

    async def _by_name(self, names: list[str]) -> dict[str, nats_batch.Last]:
        """The last message of each of the subjects names, read without a consumer. A page of them counts only from a
        server that holds what the leader held when this began, and a name it has nothing for is asked of the leader by
        itself, so nothing that ends a page early reads as missing."""
        keys = [name.removeprefix(self._prefix) for name in names]
        found = dict(zip(names, (await self._last_all(keys))[0]))
        missing = [name for name, last in found.items() if last is None]
        found |= zip(missing, await nats_batch.one_by_one(self._bus._js, self._stream, missing))
        return {name: last for name, last in found.items() if last is not None}

    async def _newest(self) -> int:
        """The sequence of the last message the stream's leader stored, or what this reader needs of a server while the
        leader is believed."""
        asked = time.monotonic()
        if asked - self._asked_at < self._believed_s:
            return self._needed
        with store_calls.part("last sequence"):
            newest = (await nats_batch.newest(self._bus._js, self._stream))[0]
        if not self._believed_s:
            return newest
        self._asked_at = asked
        return self._seen(newest)

    def _seen(self, sequence: int) -> int:
        """What this reader needs of a server, raised to a sequence one held; a reader that does not believe the leader
        needs nothing."""
        if self._believed_s:
            self._needed = max(self._needed, sequence)
        return self._needed

    def _wrote(self, answer: dict[str, Any]) -> None:
        """A server must hold what this reader stored. An answer that names no sequence has the leader asked again."""
        if sequence := int(answer.get("seq") or 0):
            self._seen(sequence)
        else:
            self._asked_at = -math.inf

    async def _caught_up(
        self, subjects: list[str], leader: asyncio.Future[int], **start: int
    ) -> tuple[dict[str, nats_batch.Last], int, int]:
        """The last messages of subjects in one answer, asked for again, at most REPEATS times, while the server that
        answers holds less than leader names, the sequence the leader had when the read began or a revision read from it.
        Each wait is twice the one before. An answer that had no room for all of them is not asked for again. A few subjects are not asked for again
        once REPEAT_S went by since the first answer: the leader answers them in one round, and a hook has a second for
        its whole read. A reader that believes the leader needs the sequence the answer names from then on."""
        found = await self._together(subjects, **start)
        ends = time.monotonic() + REPEAT_S if len(subjects) <= nats_batch.READERS else math.inf
        for turn in range(REPEATS):
            _, upto, left = found
            if left or not 0 <= upto < await leader or time.monotonic() > ends:
                break
            await asyncio.sleep(LAG_S * 2**turn)
            found = await self._together(subjects, **start)
        self._seen(found[1])
        return found

    async def _together(self, subjects: list[str], **start: int) -> tuple[dict[str, nats_batch.Last], int, int]:
        """The last messages of subjects in one answer, with seq those from that sequence on, the last sequence its
        server had stored then, and how many more there are, because an answer ends once it holds ANSWER_BYTES, a page
        of a plain read at FEW_BYTES. Each message names the one sent before it, so an answer that lost one on the way
        fails.

        Any server that holds the stream may answer, one that lags too, so the caller compares that sequence with the
        leader's. It is -1 when there is no such answer: too many subjects match, or none does. A connection has ROOM
        places for them: a page of a plain read takes one and every other answer as many as leave ANSWERS of them at
        once, so that they and one paced listing stay below what the server lets wait. They are taken one reader at a
        time, so a wide answer is not kept waiting by the pages that come after it."""
        nc, held = self._bus._nc, 0
        places = 1 if isinstance(subjects, Few) else ROOM // ANSWERS
        free, turn = nats_batch.room(nc, "answers", ROOM), nats_batch.room(nc, "answers turn", 1)
        try:
            with record_waits.part("answer_room"):
                async with turn:
                    while held < places:
                        await free.acquire()
                        held += 1
            return await nats_again.ask(nc, lambda: self._answer(subjects, **start), self._refused_since())
        finally:
            for _ in range(held):
                free.release()

    def _refused_since(self) -> Callable[[], object]:
        """Names the right on this bucket the server refused this login from now on, if it did."""
        since = time.monotonic()
        return lambda: self._bus._refusals.naming(self.bucket, since)

    async def _answer(self, subjects: list[str], **start: int) -> tuple[dict[str, nats_batch.Last], int, int]:
        nc, held = self._bus._nc, dict[str, nats_batch.Last]()
        answers = await nc.subscribe(nc.new_inbox())
        began, requested_at = time.monotonic(), datetime.now(UTC).isoformat()
        published_at, last_reply_at = None, None
        sent, received, status = 0, 0, None
        phase, outcome = "publish", "returned"
        try:
            most = FEW_BYTES if isinstance(subjects, Few) else ANSWER_BYTES
            asked = json.dumps({"multi_last": subjects, "max_bytes": most, **start}).encode()
            direct = f"{self._api}.DIRECT.GET.{self._stream}"
            nats_payload.validate(nc, direct, asked)
            await nc.publish(direct, asked, reply=answers.subject)
            published_at = datetime.now(UTC).isoformat()
            while True:
                phase = "reply"
                with record_waits.part("answer_reply"):
                    message = await answers.next_msg(timeout=COMMIT_S)
                received += 1
                last_reply_at = datetime.now(UTC).isoformat()
                phase = "check"
                headers: dict[str, str] = message.headers or {}
                status = headers.get("Status")
                if status not in (None, END_OF_BATCH):
                    phase, outcome = "status", "status"
                    return held, -1, 0
                if int(headers[BEFORE]) != sent:
                    raise BusTimeout
                if status:
                    phase = "complete"
                    return held, int(headers.get(UP_TO, -1)), int(headers[LEFT])
                sent = int(headers[SEQUENCE])
                held[headers[SUBJECT]] = nats_batch.Last(message.data or b"", headers, sent)
        except (Exception, asyncio.CancelledError) as error:
            outcome = type(error).__name__
            raise
        finally:
            with suppress(Exception):
                wall_ms = (time.monotonic() - began) * 1000
                if status != "404" and (outcome != "returned" or wall_ms > 1000):
                    report = {
                        "stream": self._stream,
                        "reply": answers.subject,
                        "subjects": len(subjects),
                        "requested_at": requested_at,
                        "published_at": published_at,
                        "last_reply_at": last_reply_at,
                        "finished_at": datetime.now(UTC).isoformat(),
                        "wall_ms": wall_ms,
                        "replies": received,
                        "last_sequence": sent,
                        "last_status": status,
                        "phase": phase,
                        "outcome": outcome,
                    }
                    logger = logging.getLogger(__name__)
                    if not hook_process.active and logger.hasHandlers():
                        logger.warning("record-listing-answer %s", json.dumps(report, separators=(",", ":")))
                    else:
                        from hooks.common import log

                        log("record-listing-answer", report)
            await answers.unsubscribe()

    def under(self, *parts: str) -> dict[str, Record]:
        """Every record held below the key parts name, all of them for no part."""
        return self.below(key_of(*parts))

    def below(self, root: str, beside: str = "", revision: int = 0) -> dict[str, Record]:
        """Every record held below the stored name root, all of them for an empty one, and never the one beside.

        The server that answers may lag. With beside, a record that is written after the ones below root in the same
        batch, a consumer's answer is asked for again until it holds beside at revision or later. Read by name, a
        page counts only from a server that holds what the leader held when the read began, which is no less."""
        wanted = f"{root}.>" if root else ">"
        found = self._run(self._below(wanted, beside, revision))
        if found is None:
            found = self._listed(self._prefix + wanted)
            found.pop(self._prefix + beside, None)
        return {
            subject.removeprefix(self._prefix): Record(nats_payload.expanded(last.data), last.seq)
            for subject, last in found.items()
            if last.headers.get(OPERATION) is None and not subject.startswith(f"{self._prefix}{CHECKS}.")
        }

    def _listed(self, wanted: str) -> dict[str, nats_batch.Last]:
        """The last message of each subject that matches wanted, read by name: the names in one call, then LISTED of
        them a call. Each call has the loop's limit for itself, so a long listing costs time and never one limit."""
        found: dict[str, nats_batch.Last] = {}
        for page in batched(self._run(self._subjects(wanted)), LISTED):
            found |= self._run(self._by_name([*page]))
        return found

    def since(self, root: str, after: int, revision: int) -> dict[str, Record] | None:
        """The records below the stored name root written after the sequence after, a dropped one with no value, as a
        server holds them that holds revision. None when no single answer can tell, or this login may not ask for one."""
        found = self._run(self._since(f"{self._prefix}{root}.>", after, revision))
        if found is None:
            return None
        return {subject.removeprefix(self._prefix): _record(last) for subject, last in found.items()}

    @property
    def tells_moves(self) -> bool:
        """Whether this login may ask for several records in one answer, which moved needs."""
        return self._direct

    def moved(self, keys: list[str], after: int) -> tuple[bool, int]:
        """Whether one of keys was written after the sequence after, asked in one request, and the sequence up to which
        that is known. The gate is asked for as well, so an answer that holds nothing names how far its server is; one
        that names nothing counts as moved. A server that is not as far as after leaves after as it was."""
        subjects = [*{self._prefix + key: None for key in (*keys, GATE)}]
        found, upto, _ = self._run(self._together(subjects, seq=after + 1))
        return bool(found) or upto < 0, max(after, upto)

    async def _since(self, wanted: str, after: int, revision: int) -> dict[str, nats_batch.Last] | None:
        if not self._direct:
            return None
        least = max(revision, self._needed)
        needed: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        needed.set_result(least)
        found, upto, left = await self._caught_up([wanted], needed, seq=after + 1)
        return found if upto >= least and not left else None

    async def _below(self, wanted: str, beside: str, revision: int) -> dict[str, nats_batch.Last] | None:
        """A reader that asks the leader lists the names there and reads them by name, for which this answers None: one
        request for all below wanted has its server load the block of each record inside one hold of the stream. One
        that believes the leader for a while, a hook, has no second request for it and asks for them in one answer."""
        subjects = [self._prefix + wanted, *([self._prefix + beside] if beside else [])]
        if self._believed_s:
            leader = asyncio.ensure_future(self._newest())
            (found, upto, left), newest = await asyncio.gather(self._caught_up(subjects, leader), leader)
            if upto >= newest and not left:
                found.pop(self._prefix + beside, None)
                return found
        if not self._by_consumer:
            return None
        for _ in range(LAGS):
            found = await nats_batch.last_per_subject(self._bus._js, self._stream, subjects, paced=True)
            mark = found.pop(self._prefix + beside, None) if beside else None
            if not beside or (mark is not None and mark.seq >= revision):
                return found
            await asyncio.sleep(LAG_S)
        raise RuntimeError(f"a server of {self._stream} stays behind its leader")

    def notes(self, root: str) -> dict[str, dict[str, str]]:
        """The headers of every record held below the stored name root, none that is held all along left out."""
        wanted = f"{self._prefix}{root}.>"
        found = self._run(self._headers(wanted)) if self._by_consumer else self._listed(wanted)
        return {
            subject.removeprefix(self._prefix): last.headers
            for subject, last in found.items()
            if last.headers.get(OPERATION) is None
        }

    async def _mark(self) -> str:
        """The subject of a message stored now, behind every one the server was sent before it."""
        mark = f"{self._prefix}{CHECKS}.{secrets.token_hex(8)}"
        answer = await self._bus._nc.request(mark, b"", timeout=COMMIT_S, headers={LIFE: f"{MARK_LIFE_S}s"})
        stored: dict[str, Any] = json.loads(answer.data)
        if error := stored.get("error"):
            raise APIError.from_error(error)
        self._wrote(stored)
        return mark

    async def _headers(self, wanted: str) -> dict[str, nats_batch.Last]:
        mark = await self._mark()
        found, held = await asyncio.gather(
            nats_batch.headers_up_to(self._bus._js, self._stream, [wanted], mark), self._subjects(wanted)
        )
        late = [subject for subject in held if subject not in found]
        records, _ = await self._last_all([subject.removeprefix(self._prefix) for subject in late])
        for subject, last in zip(late, records):
            if last is not None:
                found[subject] = nats_batch.Last(b"", last.headers or {}, last.seq)
        return found

    def written(self, names: list[str]) -> dict[str, int]:
        """When each part of names that is held was written, read without its value."""
        subjects = [self._prefix + name for name in names]
        if self._by_consumer:
            js = self._bus._js
            read = nats_batch.last_per_subject(js, self._stream, subjects, headers_only=True, paced=True)
        else:
            read = self._by_name(subjects)
        found: dict[str, nats_batch.Last] = self._run(read)
        return {
            subject.removeprefix(self._prefix): int(last.headers.get(WRITTEN) or 0)
            for subject, last in found.items()
            if last.headers.get(OPERATION) is None
        }

    def now_ms(self) -> int:
        """The server's clock, so an end means the same moment on every host. Its distance from the boot clock, which no
        correction of this host's time moves, is measured each CLOCK_S and after the host slept. A login whose own claims
        do not let it ask is refused here, without a request."""
        apart, measured = self._clock
        if not measured.within(CLOCK_S):
            if not self._readable:
                raise StateRefused(f'nats: permissions violation for publish to "{self._info_subject.lower()}"')
            measured = Moment.now()
            served = self._run(self._served_at())
            apart = served - (measured.boot_s + boot_s()) / 2
            self._clock = (apart, measured)
        return int((boot_s() + apart) * 1000)

    async def _served_at(self) -> float:
        return datetime.fromisoformat((await self._info())["ts"]).timestamp()

    async def _info(self) -> dict[str, Any]:
        return await nats_batch.info(self._bus._nc, self._info_subject, timeout=COMMIT_S)

    def stored(self, begin: int, *, root: str = "", count: int | None = None) -> tuple[dict[str, int], int]:
        """The names of at most count records with their sequences, in the order they were stored from begin on,
        and the sequence the next page begins at, 0 after the last one. A dropped record is left out.

        An empty root pages the whole bucket; a table root pages only its direct parts."""
        subject = f"{self._prefix}{root}.*" if root else f"{self._prefix}>"
        read = nats_batch.page_from(
            self._bus._js, self._stream, subject, max(begin, 1), PAGE if count is None else count
        )
        found, after = self._run(read)
        names = {
            subject.removeprefix(self._prefix): last.seq
            for subject, last in found.items()
            if last.headers.get(OPERATION) is None
        }
        return names, after

    def names(self, *parts: str) -> list[str]:
        """Every key below the key parts name, all of them for no part; one dropped a short while ago is still named."""
        return self.matching(f"{key_of(*parts)}.>" if parts else ">")

    def matching(self, wanted: str) -> list[str]:
        """The keys a NATS wildcard of stored names holds, one dropped a short while ago too."""
        subjects = self._run(self._subjects(self._prefix + wanted))
        checks = f"{self._prefix}{CHECKS}."
        return [name.removeprefix(self._prefix) for name in subjects if not name.startswith(checks)]

    async def _subjects(self, wanted: str) -> list[str]:
        return await nats_batch.subjects_under(self._bus._js, self._stream, wanted)

    def run[T](self, body: Callable[[Step], T]) -> T:
        """Run body and commit what it staged, again on fresh reads while another writer changed what it read."""
        for _ in range(ATTEMPTS):
            step = Step(self)
            result = body(step)
            try:
                self.commit(step)
            except StateConflict:
                continue
            return result
        raise StateConflict(f"the records of {self._stream} kept changing")

    def commit(self, step: Step) -> None:
        """Store what step staged if every record it read is unchanged, else raise StateConflict and store nothing.

        Fresh parts that do not fit go ahead. Their first parts are checked in the final batch where there is room;
        otherwise that batch checks the stream sequence acknowledged for the last ahead batch, so a sweep intervened
        only if the final batch refuses. The checked records come last, so a server that holds one holds its parts.
        """
        if not step.writes and not step.unchecked:
            return self.verify(step, list(step.read))
        name, rest = secrets.token_hex(8), {**step.unchecked, **step.writes}
        if len(rest) > BATCH_LIMIT:
            raise TooLarge(f"a step of {len(rest)} records is over the {BATCH_LIMIT} one batch may hold")
        self._refuse_denied([*step.fresh, *rest])
        firsts: dict[str, Record] = {}
        ahead_at: int | None = None
        if len(rest) + len(step.fresh) <= BATCH_LIMIT:
            rest = {**step.fresh, **rest}
        else:
            for ahead in batched(step.fresh.items(), BATCH_LIMIT):
                ahead_at = self._send(
                    [self._message(step, key, write, "") for key, write in ahead], secrets.token_hex(16)
                )
                if not ahead_at:
                    raise StateConflict(f"{self._stream} stored parts of a step without naming their sequence")
            firsts = self._firsts(step)
            step.read = {**firsts, **step.read}
        only_read = [key for key in step.read if key not in step.writes]
        room = BATCH_LIMIT - len(rest)
        self.verify(step, only_read[room:])
        messages = [self._message(step, key, write, name) for key, write in rest.items()]
        messages += self._checks(step, only_read[:room])
        if len(firsts) > room:
            messages[0][2]["Nats-Expected-Last-Sequence"] = str(ahead_at)
        with self._settled(step, name):
            self._send(messages, name)

    def _refuse_denied(self, keys: list[str]) -> None:
        """Raise the refusal of the first of keys this login's own claims do not let it write, before anything is sent:
        the server never answers such a write, and the caller would wait COMMIT_S for it, maybe with a lock held."""
        denied = next((key for key in keys if not allows(self._rights, self._prefix + key)), None)
        if denied is None:
            return
        refusal = f'nats: permissions violation for publish to "{(self._prefix + denied).lower()}"'
        logging.getLogger(__name__).warning("record write not sent: %s", refusal)
        raise StateRefused(refusal)

    def _firsts(self, step: Step) -> dict[str, Record]:
        """The first stored part of each value step is about to name; a sweep drops that one before the others."""
        names = {name.rpartition(".")[0]: name for name in sorted(step.fresh, reverse=True)}
        found = self.many([*names.values()])
        if any(record.value is None for record in found.values()):
            raise StateConflict(f"parts of {self._stream} were swept before a step named them")
        return found

    def _send(self, messages: list[Message], name: str) -> int | None:
        for subject, data, headers in messages:
            nats_payload.validate(self._bus._nc, subject, data, headers)
        since = time.monotonic()
        try:
            return self._run(self._publish(messages, name))
        except APIError as error:
            if error.err_code not in CHANGED:
                self._name_refusal(since, error)
            raise

    def load(self, writes: Mapping[str, Write]) -> None:
        """Store records whatever is held under their names, for a bucket no step uses yet."""
        self._refuse_denied([*writes])
        for some in batched(writes.items(), BATCH_LIMIT):
            self._send([self._message(Step(self), key, write, "") for key, write in some], secrets.token_hex(16))

    def verify(self, step: Step, keys: list[str]) -> None:
        """Raise StateConflict unless each of keys is still at the revision step read."""
        if any(found.revision != step.read[key].revision for key, found in self.many(keys).items()):
            raise StateConflict(f"a record of {self._stream} changed meanwhile")

    def _message(self, step: Step, key: str, write: Write, name: str) -> Message:
        limit = self._bus._nc.max_payload - nats_payload.KV_HEADER_BUDGET
        headers = {**write.notes}
        if key in step.writes:
            before = step.read[key]
            headers |= {STEP: " ".join((name, *before.steps)[:STEPS_KEPT]), LAST: str(before.revision)}
        if write.life_s:
            headers[LIFE] = f"{write.life_s}s"
        if write.value is None:
            headers[OPERATION] = DELETE
        value = write.value or b""
        if len(value) > limit:
            value = nats_payload.COMPRESSED + zlib.compress(value)
        return self._prefix + key, value, headers

    def _checks(self, step: Step, only_read: list[str]) -> Iterator[Message]:
        for number, key in enumerate(only_read):
            headers = {LAST: str(step.read[key].revision), LAST_OF: self._prefix + key, LIFE: "1s"}
            yield f"{self._prefix}{CHECKS}.{number}", b"", headers

    async def _publish(self, messages: list[Message], name: str) -> int | None:
        """Send messages as one batch. One that names the revision of a record it writes is sent again when its
        connection fell or its stream is offline for a moment, since the server stores it once at most."""
        if not self._ready_for_writes:
            await nats_replicas.ready(self._bus._js, self._stream)
            self._ready_for_writes = True
        if any(LAST in headers and LAST_OF not in headers for _, _, headers in messages):
            stored = await nats_again.guarded(
                self._bus._nc, lambda: self._committed(messages, name), self._refused_since()
            )
        else:
            stored = await self._committed(messages, name)
        if self.on_stored is not None:
            self.on_stored([subject for subject, _, _ in messages])
        self._wrote(stored)
        return stored.get("seq")

    async def _committed(self, messages: list[Message], name: str) -> dict[str, Any]:
        """Send messages as one batch and wait for the answer of its commit alone: the server takes the writes of a
        stream in turn with reads of it, so each answer waited for stands in that line once more. A batch it calls
        incomplete stored nothing and is sent again, then with a wait for its first answer, which names a refusal."""
        stored = await self._batch(messages, name)
        error: Any = stored.get("error")
        if error and len(messages) > 1 and error.get("err_code") == INCOMPLETE:
            stored = await self._batch(messages, name, started=True)
            error = stored.get("error")
        if error:
            raise APIError.from_error(error)
        return stored

    async def _batch(self, messages: list[Message], name: str, started: bool = False) -> dict[str, Any]:
        """The answer to the commit of messages, or with started the refusal of the first of them. One message alone is
        no batch: the server checks it all the same, and for each batch of a stream with one copy it builds a store on
        disk and syncs it several times, in the one loop that takes every write of the stream."""
        nc, stored = self._bus._nc, dict[str, Any]()
        for number, (subject, data, headers) in enumerate(messages, 1):
            last = number == len(messages)
            if len(messages) > 1:
                headers = {**headers, "Nats-Batch-Id": name, "Nats-Batch-Sequence": str(number)}
                if last:
                    headers["Nats-Batch-Commit"] = "1"
            if not last and (number > 1 or not started):
                await nc.publish(subject, data, headers=headers)
                continue
            with store_calls.part("commit" if last else "first answer"):
                answer = await nc.request(subject, data, timeout=COMMIT_S, headers=headers)
            stored |= json.loads(answer.data or b"{}")
            if "error" in stored:
                break
        return stored

    @contextmanager
    def _settled(self, step: Step, name: str) -> Generator[None, None, None]:
        """A lost answer is settled by reading the written records back: any of them names the last STEPS_KEPT steps that
        wrote it, so also one that others replaced since. So is a refusal, which may be one of another thread that came
        while the answer was lost."""
        try:
            yield
        except APIError as error:
            if error.err_code in CHANGED:
                raise StateConflict(f"a record of {self._stream} changed meanwhile") from error
            raise
        except (BusTimeout, StateRefused) as error:
            if step.writes and (self._holds(step, name) or self._holds_after_all(step, name)):
                return
            if isinstance(error, nats_again.SentAgain):
                raise StateConflict(f"a record of {self._stream} changed meanwhile") from error
            raise

    def _holds(self, step: Step, name: str) -> bool:
        """The leader is asked again first: the answer that named how far the write went was lost."""
        self._asked_at = -math.inf
        found: list[nats_batch.Last | None] = self._run(self._last_all([*step.writes]))[0]
        return any(last is not None and name in _steps(last) for last in found)

    def _holds_after_all(self, step: Step, name: str) -> bool:
        """Whether step is stored once the server took every message sent before now, the last of step's too: it takes
        those of a stream in turn and answers the mark after them."""
        with suppress(NatsError, StateRefused):
            self._run(self._mark())
        return self._holds(step, name)
