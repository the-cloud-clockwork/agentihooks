"""Reads the last message of many JetStream subjects through short lived consumers that each fit the payload limit."""

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field, replace
from typing import Any, cast
from weakref import WeakKeyDictionary

from nats.aio.msg import Msg
from nats.aio.subscription import Subscription
from nats.errors import Error as NatsError
from nats.errors import TimeoutError as BusTimeout
from nats.js import JetStreamContext
from nats.js.errors import APIError, NotFoundError

from . import nats_again, nats_payload, nkey
from .bus import StateEntry
from .nats_names import permits

INACTIVE_NS = 1_000_000_000
TIMEOUT_S = 5.0
PAGE_S = 2.0
ELECTION_S = 0.1
FOLLOWED_NS = 3_000_000_000
WIDE = 256
READERS = 16
OVERLAP = 1000
NO_MESSAGE = 10037
KV_OPERATION = "KV-Operation"
BEAT_NS = 100_000_000
STATUS, CONTROL, STALLED = "Status", "100", "Nats-Consumer-Stalled"
SENT, PASSED = "Nats-Last-Consumer", "Nats-Last-Stream"


_ROOMS: WeakKeyDictionary[Any, dict[str, asyncio.Semaphore]] = WeakKeyDictionary()
_REMOVES: WeakKeyDictionary[Any, dict[str, bool]] = WeakKeyDictionary()


async def available(subscription: JetStreamContext.PullSubscription, batch: int, timeout: float) -> list[Msg]:
    bound = cast(Any, subscription)
    messages: list[Msg] = []
    while bound.pending_msgs and len(messages) < batch:
        msg = await bound._sub.next_msg(timeout=timeout)
        if not JetStreamContext.is_status_msg(msg):
            messages.append(msg)
    if len(messages) == batch:
        return messages
    await bound._nc.publish(
        bound._nms, json.dumps({"batch": batch - len(messages), "no_wait": True}).encode(), bound._deliver
    )
    deadline = asyncio.get_running_loop().time() + timeout
    while len(messages) < batch:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return messages
        try:
            msg = await bound._sub.next_msg(timeout=remaining)
        except BusTimeout:
            return messages
        status = JetStreamContext.is_status_msg(msg)
        if status == CONTROL:
            continue
        if status in {"404", "408", "409"}:
            return messages
        if status:
            raise APIError.from_msg(msg)
        messages.append(msg)
    return messages


def room(connection: Any, name: str, size: int) -> asyncio.Semaphore:
    """The places a connection has for one kind of large read, whoever asks for it. The server closes a connection for
    which more than 64 MiB wait, and everything else that uses the connection fails with it."""
    return _ROOMS.setdefault(connection, {}).setdefault(name, asyncio.Semaphore(size))


def in_streams_account(js: JetStreamContext) -> bool:
    """Whether the login is in the account that holds the streams. One in an account of its own reaches the API under
    another name and makes no consumer and no stream, nor does it purge."""
    return js._prefix == nkey.DEFAULT_API  # pyright: ignore[reportPrivateUsage]


@dataclass(frozen=True)
class Last:
    data: bytes
    headers: dict[str, str]
    seq: int
    changed_ms: int | None = field(default=None, compare=False)


def _body(
    stream: str,
    subjects: list[str],
    deliver: str,
    headers_only: bool = False,
    paced: bool = False,
    begin: int = 0,
    rate: int = 0,
) -> bytes:
    config = {
        "deliver_policy": "by_start_sequence" if begin else "last_per_subject",
        "ack_policy": "none",
        "filter_subjects": subjects,
        "deliver_subject": deliver,
        "inactive_threshold": INACTIVE_NS,
        "mem_storage": True,
        "num_replicas": 1,
        "idle_heartbeat": BEAT_NS,
        **({"opt_start_seq": begin} if begin else {}),
        **({"headers_only": True} if headers_only else {}),
        **({"flow_control": True} if paced else {}),
        **({"rate_limit_bps": rate * 8} if rate else {}),
    }
    return json.dumps({"stream_name": stream, "config": config}).encode()


def _groups(stream: str, subjects: list[str], deliver: str, limit: int, rate: int = 0) -> list[list[str]]:
    """Splits subjects into runs whose consumer create fits limit; a subject too long alone is a run of its own."""
    base = len(_body(stream, [], deliver, rate=rate))
    groups: list[list[str]] = []
    sizes: list[int] = []
    for subject in subjects:
        length = len(json.dumps(subject).encode())
        if groups and sizes[-1] + 2 + length <= limit:
            groups[-1].append(subject)
            sizes[-1] += 2 + length
        else:
            groups.append([subject])
            sizes.append(base + length)
    return groups


def _shared(subjects: list[str]) -> str:
    """The longest token prefix every subject extends by at least one token, or an empty string."""
    split = [subject.split(".") for subject in subjects]
    common = min(len(tokens) for tokens in split) - 1
    for index in range(common):
        if any(tokens[index] != split[0][index] for tokens in split):
            common = index
            break
    return ".".join(split[0][:common])


async def last_per_subject(
    js: JetStreamContext,
    stream: str,
    subjects: list[str],
    headers_only: bool = False,
    paced: bool = False,
    rate: int = 0,
) -> dict[str, Last]:
    """Maps each subject that holds a message to its last one, without its data for headers_only.

    More than WIDE subjects under one shared prefix are read through one wildcard consumer, since a create naming
    tens of thousands of filters outlasts its timeout; fewer go in runs of named filters whose create fits the limit.

    Any server that holds the stream may serve a consumer, one that is behind the leader too. The read goes on until
    that server holds what the leader held when the read began, and fails when it stays behind.

    A subject that is written again before it was sent may be left out. When a write during the read shows, or fewer
    messages came than the server counted, the subjects still missing are read from the leader, one request each, also
    named ones that never held a message. For a wildcard the leader is first asked for the names under it, one request
    for each 100,000 of them: 26 ms for 50,890 names of which the listing itself took 902 ms.

    The server closes a connection for which more than 64 MiB wait. With paced it sends only what the reader confirms,
    up to 32 MiB ahead, which takes the right to publish on $JS.FC of the stream. A connection reads one of these at a
    time. A message that ends its life after the server counted it is never sent; the read then ends without it.

    A caller whose login lacks that right names a rate, the bytes the server sends in a second. It has to keep up:
    what it has not taken waits in the client, which drops messages after 128 MiB, and the read then fails.
    """
    wanted = list(dict.fromkeys(subjects))
    if not wanted:
        return {}
    async with room(js._nc, "paced", 1) if paced else nullcontext():  # pyright: ignore[reportPrivateUsage]
        return await _spread(js, stream, wanted, headers_only, paced, rate)


async def _spread(
    js: JetStreamContext, stream: str, wanted: list[str], headers_only: bool, paced: bool, rate: int
) -> dict[str, Last]:
    shared = _shared(wanted) if len(wanted) > WIDE else ""
    found, lacking = await _last(js, stream, [f"{shared}.>"] if shared else wanted, headers_only, paced, rate)
    if shared:
        held = set(wanted)
        found = {subject: last for subject, last in found.items() if subject in held}
    if lacking:
        names: dict[str, None] = {}
        for one in wanted:
            wild = {"*", ">"} & set(one.split("."))
            names |= dict.fromkeys(await subjects_under(js, stream, one) if wild else [one])
        missing = [name for name in names if name not in found]
        for subject, last in zip(missing, await one_by_one(js, stream, missing)):
            if last is not None:
                found[subject] = replace(last, data=b"") if headers_only else last
    return found


async def _consumer(
    js: JetStreamContext,
    stream: str,
    group: list[str],
    headers_only: bool,
    paced: bool,
    begin: int = 0,
    rate: int = 0,
) -> tuple[Subscription, dict[str, Any]]:
    """A subscription that is sent the last message of each subject of group, or with begin every message from that
    sequence on, and what the server says about it."""
    nc = js._nc  # pyright: ignore[reportPrivateUsage]
    create = f"{js._prefix}.CONSUMER.CREATE.{stream}"  # pyright: ignore[reportPrivateUsage]
    sub = await nc.subscribe(nc.new_inbox())  # pyright: ignore[reportUnknownMemberType]
    try:
        body = _body(stream, group, sub.subject, headers_only, paced, begin, rate)
        nats_payload.validate(nc, create, body)
        reply = await nc.request(create, body, timeout=TIMEOUT_S)
        info: dict[str, Any] = json.loads(reply.data)
        if "error" in info:
            raise APIError.from_error(info["error"])
    except BaseException:
        await sub.unsubscribe()
        raise
    return sub, info


def _may_remove(nc: Any, stream: str, remove: str) -> bool:
    """Whether the login may publish remove, a removal of a consumer of stream. One that asks without the right gets a
    violation that names the stream, which reads as a refused write of it."""
    known = _REMOVES.setdefault(nc, {})
    if stream not in known:
        jwt = getattr(nc, "_user_jwt_cb", None)
        known[stream] = jwt is None or permits(bytes(jwt()).decode(), remove)
    return known[stream]


async def _end(js: JetStreamContext, stream: str, sub: Subscription, info: dict[str, Any]) -> None:
    """Ends a read and has the server remove its consumer, which it otherwise keeps for INACTIVE_NS. The read does not
    wait for the removal and does not fail with it, nor with a login that cannot be read."""
    await sub.unsubscribe()
    nc = js._nc  # pyright: ignore[reportPrivateUsage]
    remove = f"{js._prefix}.CONSUMER.DELETE.{stream}.{info['name']}"  # pyright: ignore[reportPrivateUsage]
    with suppress(NatsError, OSError, ValueError, KeyError):
        if _may_remove(nc, stream, remove):
            await nc.publish(remove, b"")  # pyright: ignore[reportUnknownMemberType]


def _read(msg: Msg) -> Last:
    stamp = getattr(msg.metadata, "timestamp", None)
    changed = int(stamp.timestamp() * 1000) if stamp is not None else None
    return Last(msg.data or b"", dict(msg.headers or {}), msg.metadata.sequence.stream, changed)


async def _numbered(js: JetStreamContext, sub: Subscription, number: int, after: int | None = None) -> Msg | None:
    """The next message of a consumer, which numbers them from 1: one lost while the client reconnected is a gap. What a
    paced consumer asks to be confirmed on the way is confirmed; its heartbeats do not make the wait longer.

    With after, a stream sequence the caller gives, it is None once a heartbeat says that the consumer sent no other
    message and is past after. A heartbeat that names after itself or a place before it proves nothing, the consumer may
    wait for its reader or for its store."""
    stop = time.monotonic() + TIMEOUT_S
    msg = await sub.next_msg(timeout=TIMEOUT_S)
    while (headers := msg.headers or {}).get(STATUS) == CONTROL:
        if asked := msg.reply or headers.get(STALLED):
            await js._nc.publish(asked, b"")  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]
        elif after is not None and headers.get(SENT) == str(number - 1) and int(headers.get(PASSED, 0)) > after:
            return None
        msg = await sub.next_msg(timeout=max(0.001, stop - time.monotonic()))
    if msg.metadata.sequence.consumer != number:
        raise BusTimeout
    return msg


def _followed(cluster: dict[str, Any]) -> bool:
    """Whether the stream's leader itself answers, in touch with most servers of the stream, itself among them.

    One that was frozen goes on naming itself until it hears of the leader the others elected meanwhile. They elect one
    after 4 seconds without a word from the old one at the earliest, and answer a leader about each second. A server
    that hears of a new leader while it answers names that one beside what it holds itself, and lists it among the
    others, where a leader never lists itself."""
    leader, others = cluster.get("leader"), cast(list[dict[str, Any]], cluster.get("replicas") or [])
    if not leader or any(one.get("name") == leader for one in others):
        return False
    return 2 * sum(one.get("active", 0) < FOLLOWED_NS for one in others) >= len(others)


async def info(nc: Any, asked: str, body: bytes = b"", timeout: float = TIMEOUT_S) -> dict[str, Any]:
    """What a server answers to asked, a request for what a stream holds."""

    async def once() -> dict[str, Any]:
        found: dict[str, Any] = json.loads((await nc.request(asked, body, timeout=timeout)).data)
        if "error" in found:
            raise APIError.from_error(found["error"])
        return found

    return await nats_again.ask(nc, once)


async def _led(js: JetStreamContext, stream: str, body: bytes = b"") -> dict[str, Any]:
    """What the stream's leader answers when it is asked about the stream.

    While a stream has no leader, any of its servers answers with what it holds itself and names none. Such an answer
    is not believed, nor is one of a former leader: it is asked again until a leader most servers follow answers, about
    TIMEOUT_S long."""
    asked = f"{js._prefix}.STREAM.INFO.{stream}"  # pyright: ignore[reportPrivateUsage]
    for _ in range(int(TIMEOUT_S / ELECTION_S)):
        found = await info(js._nc, asked, body)  # pyright: ignore[reportPrivateUsage]
        if _followed(found["cluster"]):
            return found
        await asyncio.sleep(ELECTION_S)
    raise BusTimeout


async def newest(js: JetStreamContext, stream: str) -> tuple[int, str]:
    """The sequence of the last message the stream's leader stored, and the leader's name."""
    info = await _led(js, stream)
    return info["state"]["last_seq"], info["cluster"]["leader"]


async def subjects_under(js: JetStreamContext, stream: str, wildcard: str) -> list[str]:
    """The subjects that match wildcard and hold a message, page by page as the stream's leader lists them. Each page
    begins OVERLAP names before the end of the last one, because a name that goes meanwhile moves the ones after it
    forward."""
    found: dict[str, int] = {}
    begin = 0
    while True:
        page = await _led(js, stream, json.dumps({"subjects_filter": wildcard, "offset": begin}).encode())
        listed: dict[str, int] = page["state"].get("subjects") or {}
        found |= listed
        end = begin + len(listed)
        if not listed or end >= page.get("total", 0):
            return list(found)
        begin = max(end - OVERLAP, begin + 1)


async def _last(
    js: JetStreamContext, stream: str, wanted: list[str], headers_only: bool, paced: bool, rate: int
) -> tuple[dict[str, Last], bool]:
    """The last message of each subject, and whether a held one may be left out. That is so when one came that was
    stored after the read began, which takes a place in the server's count, and when fewer came than were counted: the
    others ended their life or were written again before they were sent.

    A heartbeat ends the read only once it is past all the leader held when the read began. The server also pauses at
    a counted message that is gone, and its heartbeat then names that place with others still to be sent."""
    nc = js._nc  # pyright: ignore[reportPrivateUsage]
    found: dict[str, Last] = {}
    lacking = False
    held, leader = await newest(js, stream)
    for group in _groups(stream, wanted, nc.new_inbox(), nc.max_payload, rate):
        sub, info = await _consumer(js, stream, group, headers_only, paced, 0, rate)
        needed = held if info.get("cluster", {}).get("leader", leader) != leader else 0
        after, number = info["delivered"].get("stream_seq", 0), 0
        counted = info["num_pending"] + info["delivered"]["consumer_seq"]
        try:
            while number < counted or after < needed:
                number += 1
                if (msg := await _numbered(js, sub, number, held - 1)) is None:
                    lacking = lacking or number <= counted
                    break
                last = _read(msg)
                lacking = lacking or last.seq > held or msg.subject in found
                found[msg.subject], after = last, last.seq
        finally:
            await _end(js, stream, sub, info)
    return found, lacking


async def headers_up_to(js: JetStreamContext, stream: str, subjects: list[str], mark: str) -> dict[str, Last]:
    """The last message of each of subjects, without data, as a server has them that holds mark.

    mark is stored just before the call. A server that lags sends mark only after everything stored before it, so no
    answer is older than the call. A subject that is written again before it was sent is sent after mark and is left
    out here, so the caller has to look for it. The server's own count of what is left cannot tell: a message that is
    replaced leaves that count at once, and the one that replaces it joins it later.
    """
    async with room(js._nc, "paced", 1):  # pyright: ignore[reportPrivateUsage]
        sub, info = await _consumer(js, stream, [*subjects, mark], True, True)
        found: dict[str, Last] = {}
        number = 1
        try:
            while (msg := cast(Msg, await _numbered(js, sub, number))).subject != mark:
                found[msg.subject] = _read(msg)
                number += 1
        finally:
            await _end(js, stream, sub, info)
    return found


async def page_from(
    js: JetStreamContext, stream: str, subject: str, begin: int, size: int
) -> tuple[dict[str, Last], int]:
    """At most size messages of subject, without data and in the order they were stored from the sequence begin on, and
    the sequence the next page begins at, 0 after the last one. begin is 1 or more. A page that takes PAGE_S ends early,
    since old messages come from the server's disk and a call that outlasts the bus's limit would never get past them.

    The last page ends with what the leader held when it began: one stored later is counted too, and may expire before
    it is sent. A heartbeat ends the page only once it is past all of that, because the server starts at the first
    message it still holds, and one that comes before that message names a place past begin.

    A server behind the leader has no last page before it holds what the leader held when the page began, and one that
    stays behind fails the page."""
    found: dict[str, Last] = {}
    async with room(js._nc, "paced", 1):  # pyright: ignore[reportPrivateUsage]
        ends, number = time.monotonic() + PAGE_S, 0
        held, leader = await newest(js, stream)
        sub, info = await _consumer(js, stream, [subject], True, True, begin)
        behind = info.get("cluster", {}).get("leader", leader) != leader
        total, after = info["num_pending"] + info["delivered"]["consumer_seq"], begin - 1
        try:
            while (more := after < held and (behind or number < total)) and number < size:
                if number and time.monotonic() > ends:
                    break
                number += 1
                if (msg := await _numbered(js, sub, number, held - 1)) is None:
                    return found, 0
                found.pop(msg.subject, None)
                found[msg.subject] = _read(msg)
                after = found[msg.subject].seq
        finally:
            await _end(js, stream, sub, info)
    return found, after + 1 if more else 0


def may_stream(js: JetStreamContext, stream: str) -> bool:
    """Whether the login may make a consumer of stream and confirm what it is sent, as messages_from does."""
    jwt = getattr(js._nc, "_user_jwt_cb", None)  # pyright: ignore[reportPrivateUsage]
    asked = (f"{js._prefix}.CONSUMER.CREATE.{stream}", f"$JS.FC.{stream}.reader.1")  # pyright: ignore[reportPrivateUsage]
    return jwt is None or all(permits(bytes(jwt()).decode(), subject) for subject in asked)


async def messages_from(js: JetStreamContext, stream: str, begin: int) -> AsyncGenerator[Msg]:
    """Every message of stream from the sequence begin on, 1 or more, in the order they were stored and up to what the
    server that sends them holds. That server may be behind the leader, so the caller asks the leader for the end. It
    raises BusTimeout when a message went lost or none came in time; what came before is whole.

    One that goes before it is sent leaves the count too high. A heartbeat then ends the read, and only once it is past
    all the leader held when the read began: one that comes before the first message may name a place past begin."""
    async with room(js._nc, "paced", 1):  # pyright: ignore[reportPrivateUsage]
        held, _ = await newest(js, stream)
        sub, info = await _consumer(js, stream, [], False, True, begin)
        total = info["num_pending"] + info["delivered"]["consumer_seq"]
        try:
            for number in range(1, total + 1):
                if (msg := await _numbered(js, sub, number, held - 1)) is None:
                    return
                yield msg
        finally:
            await _end(js, stream, sub, info)


async def one_by_one(js: JetStreamContext, stream: str, subjects: list[str]) -> list[Last | None]:
    """The last message of each subject as the stream's leader holds it, one request each and None where there is none.
    The first that fails ends the others, which would go on asking a leader that does not answer."""
    gate = asyncio.Semaphore(READERS)

    async def last(subject: str) -> Last | None:
        async with gate:
            try:
                found: Any = await cast(Any, js).get_msg(stream, subject=subject)
            except NotFoundError as error:
                if error.err_code != NO_MESSAGE:
                    raise
                return None
            stamp = getattr(found, "time", None)
            changed = int(stamp.timestamp() * 1000) if stamp is not None else None
            return Last(found.data or b"", dict(found.headers or {}), found.seq or 0, changed)

    reads = [asyncio.ensure_future(last(subject)) for subject in subjects]
    try:
        return list(await asyncio.gather(*reads))
    finally:
        for read in reads:
            read.cancel()


async def read_entries(
    js: JetStreamContext,
    stream: str,
    keys: list[str],
    subject: Callable[[str], str],
    read_chunk: Callable[[str], Awaitable[bytes]],
    revision: Callable[[Last], int],
) -> list[StateEntry | None]:
    """Answers each key, in order, with its decoded last entry, or None when it is missing or deleted. Up to READERS
    keys are asked of the leader at once, and so is every key of a login in an account of its own, which makes no
    consumer."""
    names = [subject(key) for key in keys]
    asked = list(dict.fromkeys(names))
    if len(asked) > READERS and in_streams_account(js):
        found: Mapping[str, Last | None] = await last_per_subject(js, stream, names)
    else:
        found = dict(zip(asked, await one_by_one(js, stream, asked)))
    entries: dict[str, StateEntry] = {}
    for key in dict.fromkeys(keys):
        last = found.get(subject(key))
        if last is not None and last.headers.get(KV_OPERATION) is None:
            value = await nats_payload.decode(read_chunk, last.data)
            entries[key] = StateEntry(key=key, value=value, revision=revision(last))
    return [entries.get(key) for key in keys]
