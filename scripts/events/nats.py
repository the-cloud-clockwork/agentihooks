import asyncio
import base64
import functools
import hashlib
import logging
import math
import os
import re
import socket
import sys
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Iterator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import nullcontext, suppress
from contextvars import copy_context
from dataclasses import dataclass, fields, replace
from typing import Any, cast

from nats.aio.client import Client
from nats.aio.msg import Msg
from nats.aio.subscription import Subscription
from nats.errors import NoRespondersError, NoServersError
from nats.errors import TimeoutError as FetchTimeout
from nats.js import JetStreamContext, api
from nats.js.api import StreamsListIterator
from nats.js.errors import (
    APIError,
    BadRequestError,
    KeyNotFoundError,
    KeyWrongLastSequenceError,
    NoStreamResponseError,
    NotFoundError,
    ServerError,
    ServiceUnavailableError,
)
from nats.js.kv import KeyValue

from . import nats_again, nats_batch, nats_payload, nats_remove, nats_replicas, nkey, request_counts
from .bus import (
    CALLS_UNTIL,
    NO_RESPONDERS,
    SERVE_WAITED_MS,
    Bus,
    BusClosed,
    CallRanOut,
    Delivery,
    EventLog,
    NoStream,
    PayloadTooLarge,
    StateConflict,
    StateEntry,
    StateRefused,
    StateStore,
    WorkQueue,
    calls_within,
)
from .config import BusConfig, QueuePolicy
from .dead import DEAD_STREAM, DEAD_SUBJECT, dead_letter
from .envelope import Envelope
from .lab_names import LAB_CONSUMER as LAB_CONSUMER
from .lab_names import LAB_DURABLES, LAB_STREAM, LAB_SUBJECT
from .lab_names import RELAY_CONSUMER as RELAY_CONSUMER
from .lab_names import RELAY_SUBJECT as RELAY_SUBJECT
from .nats_legacy import EVENTS_MAX_AGE_S, legacy_filters, legacy_target, provision_events
from .nats_names import existing_consumer, existing_stream, permits, queue_binding, root_stream
from .nats_readers import Readers
from .resource_names import legacy_queue_stream, legacy_stream_name
from .resource_names import queue_stream as resource_queue_stream
from .scope import RoutedLog, queue_lane, require_owner
from .serve_timing import ServeTiming
from .subjects import PREFIX, consumer_name, inbox, stream_name
from .subjects import subject as event_subject

DEFAULT_URL = "nats://127.0.0.1:4222"
EVENT_STREAM = "AGENTIHOOKS-EVENTS"
QUEUE_SUBJECT = "agentihooks.queue"
MSG_ID = "Nats-Msg-Id"
KV_HISTORY = 64
WRONG_LAST_SEQUENCE = 10071
STATE_LIMITS = {
    "hub-timers": {"history": 1, "max_bytes": 1 << 30},
    "hub-versions": {"history": 1},
    "hive-credentials": {"history": 1, "max_bytes": 1 << 28},
    "ci-lab-verdicts": {"history": 1, "max_bytes": 1 << 29, "ttl": 7 * 24 * 60 * 60},
    "ci-lab-verdicts-kept": {"history": 1, "max_bytes": 1 << 27},
}
# nats-py refuses a zero fetch timeout, and the server needs a moment to answer one that is nearly zero.
MIN_FETCH_MS = 10
LOOP_START_S = 5
LOOP_STOP_S = 5
LOOP_RUN_S = 30
FAILED_OPEN_CLOSE_S = 1
PERMISSIONS_VIOLATION = "permissions violation"
REFUSALS_KEPT = 64
TERM_CONFIRM_S = 5
FIRST_CONNECT_S = 2
_log = logging.getLogger(__name__)
ATTEMPT_BASE = "AgentiHooks-Delivery-Base"
FIRST_CONNECT_RETRIES = 5
RECONNECT_WAIT_S = 2
SERVE_WORKERS = 8
STOP_SERVING_S = 2
OPEN_WORKERS = 8
SWARM_SELECT_S = 5.0
SWARM_OPEN_S = 0.5
SWARM_RETRY_S = 5.0
TLS_END_LINE = "returning true from eof_received() has no effect when using ssl"
SERVER_FILLED = frozenset({"name", "metadata", "max_waiting", "max_ack_pending"})


def _worth_showing(record: logging.LogRecord) -> bool:
    """False only for the line asyncio logs at the end of every TLS connection of nats-py, which upgrades a plain
    stream that asyncio never marks as TLS; printed last, it hides the error a command failed with."""
    return record.getMessage() != TLS_END_LINE


logging.getLogger("asyncio").addFilter(_worth_showing)


def queue_stream(name: str) -> str:
    return resource_queue_stream(name)


def _seconds(ms: int) -> float:
    return ms / 1000


def auth_options(credentials: str | None) -> dict[str, Any]:
    if credentials is None:
        return {}
    jwt, user = nkey.parse_creds(credentials)
    return {
        "user_jwt_cb": lambda: jwt.encode(),
        "signature_cb": lambda nonce: base64.b64encode(user.sign(nonce.encode())),
        "inbox_prefix": inbox(user.public),
    }


async def _unreported(error: Exception) -> None:
    """Drop a connection error, which the open or the next call raises; log any other error in one line."""
    if not isinstance(error, (OSError, asyncio.TimeoutError, NoServersError)):
        _log.error("%s", error)


class Refusals:
    """The permissions violations a connection's server reported, which nats-py hands only to the error callback."""

    def __init__(self) -> None:
        self._seen: deque[tuple[float, str]] = deque(maxlen=REFUSALS_KEPT)

    def recording(self, then: Callable[[Exception], Awaitable[None]]) -> Callable[[Exception], Awaitable[None]]:
        async def record(error: Exception) -> None:
            text = str(error).lower()
            if PERMISSIONS_VIOLATION in text:
                self._seen.append((time.monotonic(), text))
            await then(error)

        return record

    def ending(
        self, ask: Callable[..., Awaitable[dict[str, Any]]]
    ) -> Callable[..., Coroutine[Any, Any, dict[str, Any]]]:
        """The request, raising Refused where it had no answer because the server refused its own subject. One that only
        reads is asked again when its connection fell or its stream is offline for a moment."""
        js = getattr(ask, "__self__", None)
        nc, prefix = getattr(js, "_nc", None), getattr(js, "_prefix", nkey.DEFAULT_API)

        async def once(subject: str, req: bytes, timeout: float) -> dict[str, Any]:
            since, named = time.monotonic(), f'"{subject.lower()}"'
            try:
                return await ask(subject, req, timeout=timeout)
            except FetchTimeout as error:
                if any(at >= since and named in text for at, text in self._seen):
                    raise nats_replicas.Refused from error
                raise

        async def asked(subject: str, req: bytes = b"", timeout: float = 5) -> dict[str, Any]:
            if not nats_again.reads(subject, prefix):
                return await once(subject, req, timeout)
            return await nats_again.ask(nc, lambda: once(subject, req, timeout))

        return asked

    def naming(self, bucket: str, since: float) -> str | None:
        """The newest violation since the given monotonic time on a subject of the bucket's KV stream."""
        name = bucket.lower()
        marks = (f'"$kv.{name}.', f'kv_{name}"', f"kv_{name}.")
        found = (text for at, text in reversed(self._seen) if at >= since and any(mark in text for mark in marks))
        return next(found, None)

    def newest(self) -> str:
        """The last violation the server reported, or empty text."""
        return self._seen[-1][1] if self._seen else ""


def publishes(credentials: str | None, subject: str) -> bool:
    """Whether the credential's own claims let it publish the subject; no credential means no claims restrict it."""
    return credentials is None or permits(nkey.parse_creds(credentials)[0], subject)


def purges(credentials: str | None, bucket: str) -> bool:
    """Whether the credential may purge the bucket's KV stream, which chunked values need to reclaim their pages."""
    return publishes(credentials, f"{nkey.api_name(credentials)}.STREAM.PURGE.KV_{bucket}")


@dataclass
class _Lifecycle:
    """Log a dropped and a restored bus connection; an intentional close logs nothing."""

    client: Client | None = None

    async def disconnected(self) -> None:
        """Log a drop only while the client is reconnecting, since close also calls this."""
        if self.client is not None and self.client.is_reconnecting:
            _log.warning("NATS bus disconnected")

    async def reconnected(self) -> None:
        """Log that the shared bus connection came back and have what was asked on the old one asked again."""
        _log.info("NATS bus reconnected")
        nats_again.reconnected(self.client)


def connection_name() -> str:
    """``program@host`` for the connection list of a server. The word after a program is its command only for
    agentihooks; after any other it can be a swarm, an account or a task, so it is left out."""
    program = request_counts.program_file()
    if program == "agentihooks":
        program = request_counts.program()
    return f"{program}@{socket.gethostname()}"


def connect_options(config: BusConfig) -> dict[str, Any]:
    """Bound a reconnecting client's first connect to FIRST_CONNECT_RETRIES; otherwise try twice within seconds and log no attempt."""
    named = {"name": connection_name()}
    if config.reconnect:
        return {"allow_reconnect": True, "max_reconnect_attempts": FIRST_CONNECT_RETRIES, **named}
    return {
        "allow_reconnect": False,
        "max_reconnect_attempts": 1,
        "reconnect_time_wait": 0,
        "connect_timeout": config.connect_s or FIRST_CONNECT_S,
        "error_cb": _unreported,
        **({"tls_handshake_first": True} if config.tls_first else {}),
        **named,
    }


def _logged(future: Future[Any]) -> None:
    if not future.cancelled() and (error := future.exception()) is not None:
        _log.error("bus call failed: %s", error)


class _Loop:
    def __init__(self) -> None:
        self.closed = False
        self._pid = os.getpid()
        self._loop = asyncio.new_event_loop()
        started = threading.Event()
        self._loop.call_soon(started.set)
        self.thread = threading.Thread(target=self._loop.run_forever, name="agentihooks-nats-bus", daemon=True)
        self.thread.start()
        if not started.wait(LOOP_START_S):
            self.close()
            raise RuntimeError("bus loop did not start")

    @property
    def inherited(self) -> bool:
        """Whether this process was forked from the one that opened the bus, whose loop thread did not follow it."""
        return self._pid != os.getpid()

    def _refuse_dead(self, coro: Coroutine[Any, Any, Any]) -> None:
        if self.closed or self.inherited:
            coro.close()
            raise BusClosed("bus is closed" if self.closed else "bus was opened by another process; open a new one")

    def run(self, coro: Coroutine[Any, Any, Any]) -> Any:
        self._refuse_dead(coro)
        name, began = getattr(coro, "__qualname__", type(coro).__name__), time.monotonic()
        left = CALLS_UNTIL.get() - began
        if left <= 0:
            coro.close()
            raise CallRanOut(f"the deadline the calls share passed before {name}")
        request_counts.called()
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=min(LOOP_RUN_S, left))
        except TimeoutError as error:
            raised = future.done()
            future.cancel()
            if raised:
                raise
            raise CallRanOut(f"{name} had no end after {time.monotonic() - began:.1f} s") from error

    def submit(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Runs ``coro`` on the bus loop without waiting for it, logging the error it ends with."""
        self._refuse_dead(coro)
        request_counts.called()
        asyncio.run_coroutine_threadsafe(coro, self._loop).add_done_callback(_logged)

    def drop(self, client: Client) -> None:
        """Closes the client of a failed opening within its own limit, whatever is left of the deadline the calls share,
        and keeps an error of the close to itself, so the caller sees the one the opening failed with."""

        async def closed() -> None:
            await asyncio.wait_for(client.close(), FAILED_OPEN_CLOSE_S)

        with suppress(Exception):
            asyncio.run_coroutine_threadsafe(closed(), self._loop).result(timeout=2 * FAILED_OPEN_CLOSE_S)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._loop.call_soon_threadsafe(self._loop.stop)
        self.thread.join(LOOP_STOP_S)
        if self.thread.is_alive():
            raise RuntimeError("bus loop did not stop")
        self._loop.close()


def _consumer_config(durable: str, subject: str, policy: QueuePolicy) -> api.ConsumerConfig:
    backoff = [_seconds(ms) for ms in policy.backoff_ms[: policy.max_deliver - 1]]
    return api.ConsumerConfig(
        durable_name=durable,
        filter_subject=subject,
        max_deliver=-1,
        ack_wait=_seconds(policy.ack_wait_ms),
        backoff=backoff or None,
        inactive_threshold=None if policy.inactive_ms is None else _seconds(policy.inactive_ms),
    )


def _holds(stored: api.ConsumerConfig, wanted: api.ConsumerConfig) -> bool:
    """Whether ``stored`` is what the server keeps after a write of ``wanted``: it adds the fields of ``SERVER_FILLED``
    and takes the first backoff step as the ack wait."""
    kept = replace(wanted, ack_wait=wanted.backoff[0]) if wanted.backoff else wanted
    names = [field.name for field in fields(kept) if field.name not in SERVER_FILLED]
    return all((getattr(stored, name) or None) == (getattr(kept, name) or None) for name in names)


async def _ensure_consumer(
    js: JetStreamContext,
    stream: str,
    durable: str,
    subject: str,
    policy: QueuePolicy,
    provision: bool,
    start_sequence: int | None = None,
) -> api.ConsumerInfo | None:
    wanted = legacy_filters(subject) if stream in {EVENT_STREAM, "AGENTIHOOKS_EVENTS"} else [subject]
    info: api.ConsumerInfo | None = None
    try:
        info = await js.consumer_info(stream, durable)
    except NotFoundError:
        if not provision:
            raise
    else:
        found = info.config.filter_subjects or [info.config.filter_subject]
        if found != wanted and not (stream in {EVENT_STREAM, "AGENTIHOOKS_EVENTS"} and found == [subject]):
            raise ValueError(f"durable consumer {durable!r} filters {found[0]!r}, not {subject!r}")
    if provision:
        config = _consumer_config(durable, subject, policy)
        if info is not None:
            config = replace(
                config,
                deliver_policy=info.config.deliver_policy,
                opt_start_seq=info.config.opt_start_seq,
                opt_start_time=info.config.opt_start_time,
            )
        elif start_sequence is not None:
            config = replace(config, deliver_policy=api.DeliverPolicy.BY_START_SEQUENCE, opt_start_seq=start_sequence)
        if len(wanted) > 1:
            config.filter_subject, config.filter_subjects = None, wanted
        if stream.endswith(("-DEAD", "_DEAD")):
            config.max_deliver = policy.max_deliver
        if info is None or not _holds(info.config, config):
            info = await js.add_consumer(stream, config=config)
    return info


async def _pull(
    js: JetStreamContext,
    stream: str,
    durable: str,
    subject: str,
    policy: QueuePolicy,
    provision: bool,
    legacy: str | None = None,
) -> tuple[JetStreamContext.PullSubscription, int | None]:
    durable = await existing_consumer(js, stream, durable, durable if legacy is None else legacy)
    info = await _ensure_consumer(js, stream, durable, subject, policy, provision)
    subscription = await js.pull_subscribe_bind(durable=durable, stream=stream)
    return subscription, None if info is None else int(info.created.timestamp() * 1000)


def _attempt(message: Msg) -> int:
    return message.metadata.num_delivered + int((message.headers or {}).get(ATTEMPT_BASE, "0"))


async def _release(js: JetStreamContext, msg: Msg, subject: str, stream: str, attempt: int, delay_ms: int) -> None:
    """Holds ``msg`` in flight for ``delay_ms``, then queues a copy whose first delivery counts as ``attempt`` and acks
    the original; the copy's id names the original's sequence, so a second hand back of it stays one copy."""
    await asyncio.sleep(_seconds(delay_ms))
    headers = {MSG_ID: f"release:{msg.metadata.sequence.stream}", ATTEMPT_BASE: str(attempt - 1)}
    await nats_payload.publish(js, subject, msg.data, stream=stream, headers=headers)
    await msg.ack()


class NatsDelivery:
    def __init__(self, loop: _Loop, msg: Msg):
        self._loop = loop
        self._msg = msg
        self.event = Envelope.decode(msg.data)
        self.attempt = _attempt(msg)

    def ack(self) -> None:
        self._loop.run(self._msg.ack())

    def nak(self, delay_ms: int = 0) -> None:
        self._loop.run(self._msg.nak(delay=_seconds(delay_ms)))

    def term(self) -> None:
        self._loop.run(self._msg.term())

    def release(self, js: JetStreamContext, subject: str, stream: str, delay_ms: int) -> None:
        self._loop.submit(_release(js, self._msg, subject, stream, self.attempt, delay_ms))


def _undecodable(message: Msg) -> Envelope:
    metadata = message.metadata
    return Envelope(
        id=f"{metadata.stream}:{metadata.sequence.stream}",
        type="undecodable",
        swarm="unknown",
        entity="message",
        key=message.subject,
        version=0,
        time=0,
        author="events",
        data={"subject": message.subject, "payload": base64.b64encode(message.data).decode("ascii")},
    )


async def _term(message: Msg) -> None:
    """Terminates ``message`` and returns once the server has applied the termination. ``Msg.term`` only publishes it,
    and the server applies acks from a queue of their own, so consumer state read right after could still count the
    message pending."""
    await message._client.request(message.reply, Msg.Ack.Term, timeout=TERM_CONFIRM_S)


class NatsConsumer:
    def __init__(
        self,
        loop: _Loop,
        subscription: JetStreamContext.PullSubscription,
        js: JetStreamContext,
        policy: QueuePolicy,
        identity: str,
        swarm: str | None = None,
        credentials: str | None = None,
    ) -> None:
        self._loop = loop
        self._subscription = subscription
        self._js = js
        self._policy = policy
        self._identity = identity
        self._swarm = swarm
        self._credentials = credentials
        self.created: int | None = None
        self.recover: Callable[[], object] | None = None

    def fetch(self, batch: int, timeout_ms: int) -> list[NatsDelivery]:
        try:
            return self._loop.run(self._fetch(batch, timeout_ms))
        except (NotFoundError, ServiceUnavailableError):
            if self.recover is None:
                raise
            self.recover()
            return self._loop.run(self._fetch(batch, timeout_ms))

    def ready(self, batch: int, timeout_ms: int) -> list[NatsDelivery]:
        try:
            return self._loop.run(self._fetch(batch, timeout_ms, nowait=True))
        except (NotFoundError, ServiceUnavailableError):
            if self.recover is None:
                raise
            self.recover()
            return self._loop.run(self._fetch(batch, timeout_ms, nowait=True))

    def start_ready(self, batch: int, timeout_ms: int) -> Future[list[NatsDelivery]]:
        coro = self._ready_fetch(batch, timeout_ms)
        self._loop._refuse_dead(coro)
        request_counts.called()
        return asyncio.run_coroutine_threadsafe(coro, self._loop._loop)

    async def _ready_fetch(self, batch: int, timeout_ms: int) -> list[NatsDelivery]:
        try:
            return await self._fetch(batch, timeout_ms, nowait=True)
        except (NotFoundError, ServiceUnavailableError):
            if self.recover is None:
                raise
            await asyncio.to_thread(self.recover)
            return await self._fetch(batch, timeout_ms, nowait=True)

    def delivered(self) -> int:
        """The last stream sequence the consumer delivered; every message still stored up to it was taken once."""
        info: api.ConsumerInfo = self._loop.run(self._subscription.consumer_info())
        return info.delivered.stream_seq if info.delivered else 0

    async def _fetch(self, batch: int, timeout_ms: int, nowait: bool = False) -> list[NatsDelivery]:
        loop = asyncio.get_running_loop()
        timeout = _seconds(max(timeout_ms, MIN_FETCH_MS))
        deadline = loop.time() + timeout
        dead_streams = {DEAD_STREAM, "AGENTIHOOKS_DEAD"}
        if self._swarm is not None:
            dead_streams.update((stream_name(self._swarm, "DEAD"), legacy_stream_name(self._swarm, "DEAD")))
        while loop.time() < deadline:
            try:
                messages = (
                    await nats_batch.available(self._subscription, batch, timeout)
                    if nowait
                    else await self._subscription.fetch(batch, timeout=timeout)
                )
            except asyncio.TimeoutError:
                return []
            deliveries = list[NatsDelivery]()
            parts = 0
            for msg in messages:
                try:
                    delivery = NatsDelivery(self._loop, msg)
                    if (
                        delivery.event.type in {"dead_payload_chunk", "dead_lettered"}
                        and msg.metadata.stream in dead_streams
                    ):
                        if delivery.event.type == "dead_payload_chunk":
                            await _term(msg)
                            parts += 1
                            continue
                        delivery.event = await _hydrate_dead(self._js, msg, delivery.event)
                except (ValueError, RecursionError):
                    event = _undecodable(msg)
                    attempts = _attempt(msg)
                else:
                    if delivery.attempt <= self._policy.max_deliver:
                        deliveries.append(delivery)
                        continue
                    event = delivery.event
                    attempts = self._policy.max_deliver
                await _publish_dead(self._js, event, self._identity, attempts, self._swarm, self._credentials)
                await _term(msg)
            if deliveries or not parts:
                return deliveries
            timeout = max(deadline - loop.time(), 0.001)
        return []


async def _publish(js: Any, subject: str, stream: str, event: Envelope, copy: str = "") -> bool:
    """Whether the stream did not hold the event yet. One sent again that it holds by then counts as stored by this
    call, because its first sending lost the answer."""
    headers, sent = {MSG_ID: copy or event.id}, 0

    async def send() -> api.PubAck:
        nonlocal sent
        sent += 1
        return await nats_payload.publish(js, subject, event.encode(), stream=stream, headers=headers)

    try:
        ack = await nats_again.ask(getattr(js, "_nc", None), send)
    except NoStreamResponseError as error:
        raise NoStream(subject) from error
    return not ack.duplicate or sent > 1


async def _publish_dead(
    js: JetStreamContext,
    event: Envelope,
    identity: str,
    attempts: int,
    swarm: str | None = None,
    credentials: str | None = None,
) -> None:
    letter = dead_letter(event, identity, attempts)
    desired = stream_name(swarm, "DEAD") if swarm is not None else DEAD_STREAM
    legacy = legacy_stream_name(swarm, "DEAD") if swarm is not None else "AGENTIHOOKS_DEAD"
    stream = await root_stream(js, desired, legacy, credentials)
    target = event_subject(swarm, "dead", letter.id) if swarm is not None else f"dead.{event.swarm}.{letter.id}"
    limit = js._nc.max_payload - nats_payload.KV_HEADER_BUDGET
    if event.type == "undecodable" and len(letter.encode()) > limit:
        template = replace(letter, id=f"{letter.id}-00000000", type="dead_payload_chunk", data={"payload": ""})
        size = limit - len(template.encode())
        payload = cast(str, event.data["payload"])
        parts = list[str]()
        for index, start in enumerate(range(0, len(payload), size)):
            part = replace(template, id=f"{letter.id}-{index:08x}", data={"payload": payload[start : start + size]})
            await _publish_letter(js, part, stream, f"{target.rsplit('.', 1)[0]}.{part.id}")
            parts.append(part.id)
        original = replace(event, data={"subject": event.data["subject"], "payload_parts": parts})
        letter = replace(letter, data={**letter.data, "event": original.to_dict()})
    await _publish_letter(js, letter, stream, target)


async def _publish_letter(js: JetStreamContext, letter: Envelope, stream: str, target: str) -> None:
    try:
        await nats_payload.publish(
            js,
            target,
            letter.encode(),
            stream=stream,
            headers={MSG_ID: letter.id, "Nats-Expected-Last-Subject-Sequence": "0"},
        )
    except APIError:
        stored = Envelope.decode((await js.get_last_msg(stream, target)).data or b"")
        if stored.id != letter.id or letter.type == "dead_payload_chunk" and stored.data != letter.data:
            raise


async def _hydrate_dead(js: JetStreamContext, message: Msg, letter: Envelope) -> Envelope:
    original = cast(dict[str, Any] | None, cast(dict[str, Any], letter.data).get("event"))
    if letter.type != "dead_lettered" or not isinstance(original, dict) or original.get("type") != "undecodable":
        return letter
    data = cast(dict[str, Any] | None, original.get("data"))
    if not isinstance(data, dict) or "payload_parts" not in data:
        return letter
    payload = list[str]()
    prefix = message.subject.rsplit(".", 1)[0]
    for identity in cast(list[str], data["payload_parts"]):
        try:
            stored = await js.get_last_msg(message.metadata.stream, f"{prefix}.{identity}")
        except NotFoundError:
            target = f"{prefix}.{hashlib.sha256(identity.encode()).hexdigest()}"
            stored = await js.get_last_msg(message.metadata.stream, target)
        part = Envelope.decode(stored.data or b"")
        if part.id != identity or part.type != "dead_payload_chunk":
            raise ValueError("dead letter payload part differs")
        payload.append(cast(str, part.data["payload"]))
    restored = {key: value for key, value in data.items() if key != "payload_parts"}
    restored["payload"] = "".join(payload)
    return replace(letter, data={**letter.data, "event": {**original, "data": restored}})


class NatsEventLog:
    def __init__(
        self,
        loop: _Loop,
        js: JetStreamContext,
        policy: QueuePolicy,
        stream: str,
        provision: bool,
        swarm: str | None = None,
        credentials: str | None = None,
    ) -> None:
        self._readers: Readers | None = None
        self._loop, self._js, self._policy = loop, js, policy
        self._credentials = credentials
        self._stream, self._provision, self._swarm = stream, provision, swarm
        self._permissions = (
            nkey.claims(nkey.parse_creds(credentials)[0])["nats"].get("pub", {}) if credentials is not None else {}
        )
        self._policies: dict[str, QueuePolicy] = {}
        self._consumers: dict[tuple[str, str], NatsConsumer] = {}
        self._lock = threading.Lock()

    def select_readers(self, readers: Readers | None) -> None:
        self._readers = readers

    def publish(self, subject: str, event: Envelope) -> bool:
        target = (
            legacy_target(subject, self._permissions)
            if self._stream in {EVENT_STREAM, "AGENTIHOOKS_EVENTS"}
            else subject
        )
        return self._loop.run(_publish(self._js, target, self._stream, event))

    def consumer(self, durable: str, subject: str, policy: QueuePolicy | None = None) -> NatsConsumer:
        """Return the consumer of ``durable`` on ``subject``, binding its pull subscription on the first call only, so
        a caller that asks again on every pass keeps one subscription on the connection."""
        with self._lock, self._readers.binding(self._swarm) if self._readers is not None else nullcontext():
            policy = policy or self._policy
            if self._policies.setdefault(durable, policy) != policy:
                raise ValueError(f"durable consumer {durable!r} already has another policy")
            start = None if self._readers is None else self._readers.resume(self._stream, durable)
            bound = self._consumers.get((durable, subject))
            if bound is not None:
                self._loop.run(self._recover(bound, subject, policy, start))
                return bound
            if start is not None:
                self._loop.run(
                    _ensure_consumer(
                        self._js, self._stream, consumer_name(durable), subject, policy, self._provision, start
                    )
                )
            subscription, created = self._loop.run(
                _pull(self._js, self._stream, consumer_name(durable), subject, policy, self._provision, durable)
            )
            consumer = NatsConsumer(
                self._loop, subscription, self._js, policy, f"events.{durable}", self._swarm, self._credentials
            )
            consumer.created = created
            if self._readers is not None:
                consumer.recover = functools.partial(self.consumer, durable, subject, policy)
            self._consumers[(durable, subject)] = consumer
            return consumer

    async def _recover(
        self, consumer: NatsConsumer, subject: str, policy: QueuePolicy, start: int | None = None
    ) -> None:
        durable = consumer._subscription._consumer
        try:
            info = await self._js.consumer_info(self._stream, durable)
        except NotFoundError:
            info = await _ensure_consumer(self._js, self._stream, durable, subject, policy, self._provision, start)
        consumer.created = None if info is None else int(info.created.timestamp() * 1000)


@dataclass(frozen=True)
class QueueNames:
    stream: str
    subject: str
    filter: str
    durable: str


def queue_names(name: str, swarm: str | None) -> QueueNames:
    if swarm is None:
        stream = queue_stream(name)
        base = f"{QUEUE_SUBJECT}.{name}"
        return QueueNames(stream, base, base, stream.removeprefix("AGENTIHOOKS-QUEUE-"))
    lane = queue_lane(swarm, name)
    base = event_subject(swarm, "queue", lane)
    return QueueNames(stream_name(swarm, f"QUEUE_{lane}"), f"{base}.work", f"{base}.>", lane)


def require_migrated(info: api.StreamInfo) -> None:
    if (info.config.metadata or {}).get("agentihooks_import_pending"):
        raise RuntimeError("scoped queue migration is incomplete")


@nats_replicas.opening
async def provision_queue(js: JetStreamContext, names: QueueNames, config: BusConfig, scoped: bool) -> None:
    if scoped:
        try:
            found = await js.stream_info(names.stream)
        except NotFoundError:
            pass
        else:
            await nats_replicas.heard(js, found)
            return
    await nats_replicas.create(
        js,
        config.replicas,
        names.stream,
        api.StreamConfig(
            subjects=[names.filter],
            retention=api.RetentionPolicy.WORK_QUEUE,
            duplicate_window=_seconds(config.dedupe_window_ms),
        ),
    )


async def _create_sealed(js: JetStreamContext, bucket: str, replicas: int, limits: Mapping[str, int]) -> KeyValue:
    """Create a bucket whose stream refuses rollups, which `create_key_value` always allows: with them, a login that may
    write one key can empty the whole bucket."""
    config = api.StreamConfig(
        name=f"KV_{bucket}",
        subjects=[f"$KV.{bucket}.>"],
        max_msgs_per_subject=limits["history"],
        max_bytes=limits.get("max_bytes", -1),
        max_age=limits.get("ttl"),
        discard=api.DiscardPolicy.NEW,
        deny_delete=True,
    )
    made = await js.add_stream(config, num_replicas=replicas)  # pyright: ignore[reportUnknownMemberType]
    await nats_replicas.heard(js, made)
    return await js.key_value(bucket)


@nats_replicas.opening
async def _bound(js: JetStreamContext, bucket: str) -> KeyValue:
    """The bucket another process made, its stream read beside it, since a bucket does not say when it was made."""
    kv, info = await asyncio.gather(js.key_value(bucket), js.stream_info(f"KV_{bucket}"), return_exceptions=True)
    if isinstance(kv, BaseException):
        raise kv
    if not isinstance(info, BaseException):
        await nats_replicas.heard(js, info)
    return kv


@nats_replicas.opening
async def provision_state(js: JetStreamContext, bucket: str, replicas: int = 1, new_replicas: int = 1) -> KeyValue:
    limits = STATE_LIMITS.get(bucket, {"history": KV_HISTORY})
    stream = f"KV_{bucket}"
    try:
        return await _create_sealed(js, bucket, max(replicas, new_replicas), limits)
    except APIError as exc:
        if exc.err_code != nats_replicas.NAME_IN_USE:
            raise
        info = await js.stream_info(stream)
        if bucket not in STATE_LIMITS and info.config.max_msgs_per_subject != limits["history"]:
            raise
    info = await nats_replicas.sealed(js, await nats_replicas.raised(js, info, replicas))
    await nats_replicas.heard(js, info)
    lowered = replace(info.config, max_msgs_per_subject=limits["history"])
    bounded = replace(lowered, max_bytes=limits.get("max_bytes", info.config.max_bytes))
    if bounded == info.config:
        return await js.key_value(bucket)
    await js.update_stream(config=lowered)
    if bounded != lowered:
        await nats_payload.reclaim_all(js, stream, f"$KV.{bucket}.")
        await js.update_stream(config=bounded)
    return await js.key_value(bucket)


HANDLED_MARKS_MAX_AGE_S = 45 * 24 * 3600.0
MARKS_STREAM = "KV_hub-versions"


async def reconcile_marks_age(js: JetStreamContext, age: float | None) -> dict[str, str]:
    failed = {} if age is None else await _marks_age_blockers(js, age)
    if failed:
        return failed
    try:
        info = await js.stream_info(MARKS_STREAM)
        if info.config.max_age == age or not info.config.max_age and age is None:
            return {}
        update = cast(Callable[..., Awaitable[api.StreamInfo]], js.update_stream)
        await update(config=replace(info.config, max_age=age))
    except Exception as error:
        failed[MARKS_STREAM] = f"{type(error).__name__}: {error}"
    return failed


async def _marks_age_blockers(js: JetStreamContext, age: float) -> dict[str, str]:
    offset = 0
    found: set[str] = set()
    failed: dict[str, str] = {}
    try:
        if not math.isfinite(age) or age <= 0:
            raise ValueError("handled marks age must be positive and finite")
        while True:
            page = cast(StreamsListIterator, await js.streams_info_iterator(offset=offset))
            for info in page:
                name = info.config.name
                if name is None or not re.fullmatch(r"AGENTIHOOKS[-_](?:[0-9a-f]+[-_])?EVENTS", name):
                    continue
                found.add(name)
                event_age = info.config.max_age
                if event_age is None or not math.isfinite(event_age) or event_age <= 0 or 2 * event_age >= age:
                    failed[name] = f"events age {event_age} must be finite and less than half marks age {age}"
            offset += len(page.streams)
            if offset >= page.total:
                break
            if not page.streams:
                raise RuntimeError("NATS stream inventory did not advance")
        if not found.intersection({"AGENTIHOOKS-EVENTS", "AGENTIHOOKS_EVENTS"}):
            failed[EVENT_STREAM] = "shared events stream is absent from inventory"
    except Exception as error:
        failed["inventory"] = f"{type(error).__name__}: {error}"
    return failed


class NatsWorkQueue:
    def __init__(
        self,
        loop: _Loop,
        js: JetStreamContext,
        name: str,
        policy: QueuePolicy,
        config: BusConfig,
        swarm: str | None = None,
    ) -> None:
        self.policy, self._loop, self._js, self._swarm = policy, loop, js, swarm
        names = queue_names(name, swarm)
        legacy = legacy_queue_stream(name) if swarm is None else legacy_stream_name(swarm, f"QUEUE_{names.durable}")
        if not config.provision and swarm is None:
            selected = loop.run(
                queue_binding(js, names.stream, legacy, names.durable, legacy.removeprefix("AGENTIHOOKS_QUEUE_"))
            )
        else:
            selected = loop.run(existing_stream(js, names.stream, legacy))
        self._stream, self._subject, self._filter = selected, names.subject, names.filter
        legacy_durable = legacy.removeprefix("AGENTIHOOKS_QUEUE_") if swarm is None else names.durable
        names = QueueNames(selected, names.subject, names.filter, names.durable)
        if config.provision:
            loop.run(provision_queue(js, names, config, swarm is not None))
        elif swarm is not None:
            found = loop.run(nats_replicas.found(js, self._stream))
            require_migrated(loop.run(nats_replicas.heard(js, found)))
        subscription, _ = loop.run(
            _pull(js, self._stream, names.durable, self._filter, policy, config.provision, legacy_durable)
        )
        self._consumer = NatsConsumer(loop, subscription, js, policy, f"queue.{name}", swarm, config.credentials)

    def offer(self, event: Envelope, copy: str = "") -> bool:
        if self._swarm is not None:
            require_owner(self._swarm, event)
        return self._loop.run(_publish(self._js, self._subject, self._stream, event, copy))

    def take(self, timeout_ms: int) -> NatsDelivery | None:
        deliveries = self._consumer.fetch(1, timeout_ms)
        return deliveries[0] if deliveries else None

    def withdraw(self, stale: Callable[[Envelope], bool]) -> int:
        """Reads each sequence the stream held when the sweep began once, last first, so a hive that takes during it
        gets the head of the line and offers published during it wait for the next sweep."""
        return sum(self._withdrawn(sequence, stale) for sequence in self._sequences())

    def recall(self, moving: Callable[[Envelope, bool], bool]) -> dict[str, str]:
        """Reads what the consumer delivered again after each delete, since a hive may take the offer just before it.
        A copy's id is the one a hand back of the original uses, so the two never make two copies."""
        copies: dict[str, str] = {}
        delivered = self._consumer.delivered()
        for sequence in self._sequences():
            offer_id = self._recalled(sequence, sequence <= delivered, moving)
            if offer_id is not None:
                delivered = self._consumer.delivered()
                copies[offer_id] = "" if sequence <= delivered else f"release:{sequence}"
        return copies

    def _recalled(self, sequence: int, taken: bool, moving: Callable[[Envelope, bool], bool]) -> str | None:
        read: list[str] = []

        def leaves(event: Envelope) -> bool:
            read.append(event.id)
            return moving(event, taken)

        return read[0] if self._withdrawn(sequence, leaves) else None

    def _sequences(self) -> range:
        """Every sequence the stream may hold now, last first."""
        info: api.StreamInfo = self._loop.run(self._js.stream_info(self._stream))
        state = info.state
        return range(state.last_seq, state.first_seq - 1, -1) if state.messages else range(0)

    def _withdrawn(self, sequence: int, stale: Callable[[Envelope], bool]) -> bool:
        msg: api.RawStreamMsg | None = self._loop.run(self._get(sequence))
        if msg is None or not stale(Envelope.decode(msg.data)):
            return False
        try:
            self._loop.run(self._delete(sequence))
        except ServerError as error:
            if error.err_code != 10057:
                raise
            return False
        except BadRequestError as error:
            if error.err_code != 10043:
                raise
            return False
        return True

    async def _delete(self, sequence: int) -> None:
        await nats_remove.remove(self._js, self._stream, sequence)

    async def _get(self, sequence: int) -> api.RawStreamMsg | None:
        try:
            return await self._js.get_msg(self._stream, sequence)
        except NotFoundError:
            return None

    def release(self, delivery: Delivery, delay_ms: int) -> None:
        """Hands the delivery back on the bus loop, so the caller takes its next offer at once; a delay past the ack
        wait lets the server redeliver the original, counted, before its copy is queued."""
        cast(NatsDelivery, delivery).release(self._js, self._subject, self._stream, delay_ms)


class NatsStateStore:
    def __init__(
        self,
        loop: _Loop,
        js: JetStreamContext,
        bucket: str,
        provision: bool,
        counts: tuple[int, int] = (1, 1),
        refusals: Refusals | None = None,
        chunked: bool = True,
    ) -> None:
        self._loop = loop
        self._js = js
        self._bucket = bucket
        self._refusals = refusals
        self._chunked = chunked
        self._kv = self._run(provision_state(js, bucket, *counts) if provision else _bound(js, bucket))

    def _run(self, coro: Coroutine[Any, Any, Any]) -> Any:
        since = time.monotonic()
        try:
            return self._loop.run(coro)
        except FetchTimeout as exc:
            if self._refusals is not None and (refusal := self._refusals.naming(self._bucket, since)):
                raise StateRefused(refusal) from exc
            raise

    async def _create_chunk(self, owner: str, key: str, value: bytes) -> None:
        subject, stream = f"$KV.{self._bucket}.{key}", f"KV_{self._bucket}"
        try:
            await nats_payload.publish(
                self._js, subject, value, stream=stream, headers=nats_payload.part_headers(owner)
            )
        except APIError as error:
            if error.err_code not in nats_payload.LOST_CREATE:
                raise

    async def _read_chunk(self, key: str) -> bytes:
        return (await self._kv.get(key)).value

    def get(self, key: str) -> StateEntry | None:
        try:
            entry = self._run(self._kv.get(key))
        except KeyNotFoundError:
            return None
        value = self._run(nats_payload.decode(self._read_chunk, entry.value or b""))
        return StateEntry(key=key, value=value, revision=entry.revision)

    def get_bounded(self, key: str, max_bytes: int) -> StateEntry | None:
        try:
            entry = self._run(self._kv.get(key))
        except KeyNotFoundError:
            return None
        value = self._run(nats_payload.decode_bounded(self._read_chunk, entry.value or b"", max_bytes))
        return StateEntry(key=key, value=value, revision=entry.revision)

    def get_many(self, keys: list[str]) -> list[StateEntry | None]:
        read = nats_batch.read_entries(
            self._js, f"KV_{self._bucket}", keys, self._kv_subject, self._read_chunk, self._last_revision
        )
        return self._run(read)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]

    def _kv_subject(self, key: str) -> str:
        return f"$KV.{self._bucket}.{key}"

    @staticmethod
    def _last_revision(last: nats_batch.Last) -> int:
        return last.seq

    def create(self, key: str, value: bytes) -> int:
        return self._run(self._write(key, value, 0, f"state key {key!r} exists"))

    def update(self, key: str, value: bytes, revision: int) -> int:
        return self._run(self._write(key, value, revision, f"state key {key!r} is not at revision {revision}"))

    def delete(self, key: str, revision: int) -> int:
        async def erase() -> int:
            try:
                await nats_again.guarded(self._js._nc, lambda: self._kv.delete(key, last=revision))
            except APIError as error:
                if error.err_code == WRONG_LAST_SEQUENCE:
                    raise StateConflict(f"state key {key!r} is not at revision {revision}") from error
                raise
            return revision

        return self._run(erase())

    async def _write(self, key: str, value: bytes, last: int, conflict: str) -> int:
        limit = nats_payload.room(self._js._nc.max_payload, key)
        part = functools.partial(self._create_chunk, key)
        value = await nats_payload.encode(part, value, limit, nats_payload.scope(key, last), chunked=self._chunked)
        try:
            revision = await nats_again.guarded(
                self._js._nc,
                lambda: self._kv.update(key, value, last=last) if last else self._kv.create(key, value),
            )
        except KeyWrongLastSequenceError as err:
            await nats_payload.discard(self._js, f"KV_{self._bucket}", f"$KV.{self._bucket}.", value)
            raise StateConflict(conflict) from err
        if self._chunked:
            await self._reclaim(key, revision)
        return revision

    async def _reclaim(self, key: str, below: int) -> None:
        subject = f"$KV.{self._bucket}.{key}"
        await nats_payload.reclaim(
            self._js, f"KV_{self._bucket}", f"$KV.{self._bucket}.", key, lambda: self._history(subject), below
        )

    async def _history(self, subject: str) -> list[bytes]:
        return await nats_payload.history(self._js, f"KV_{self._bucket}", subject)

    def watch(self, key: str, from_revision: int = 1) -> Iterator[StateEntry]:
        subject = f"$KV.{self._bucket}.{key}"
        sequence = max(from_revision, 1)
        while (msg := self._run(self._next(subject, sequence))) is not None:
            sequence = msg.seq + 1
            value = self._run(nats_payload.decode(self._read_chunk, msg.data or b""))
            yield StateEntry(key=key, value=value, revision=msg.seq)

    async def _next(self, subject: str, sequence: int):
        try:
            return await self._js.get_msg(f"KV_{self._bucket}", seq=sequence, subject=subject, next=True)
        except NotFoundError:
            return None


async def _first_connect(url: str, config: BusConfig, client: Client) -> Client:
    """Connect within the configured first connect bound; once connected, every client reconnects without end."""
    lifecycle = _Lifecycle()
    shown = re.sub(r"//[^/@]*@", "//", url)
    try:
        await client.connect(
            url,
            disconnected_cb=lifecycle.disconnected,
            reconnected_cb=lifecycle.reconnected,
            **connect_options(config),
            **auth_options(config.credentials),
        )
    except NoServersError as error:
        raise ConnectionError(
            f"nats: no server at {shown} answered the first connect within {FIRST_CONNECT_RETRIES} retries"
        ) from error
    except TimeoutError as error:
        raise TimeoutError(
            f"nats: the server at {shown} did not finish the connect handshake within {FIRST_CONNECT_S} s"
        ) from error
    lifecycle.client = client
    client.options.update(allow_reconnect=True, max_reconnect_attempts=-1, reconnect_time_wait=RECONNECT_WAIT_S)
    return client


class NatsBus:
    def __init__(self, config: BusConfig, url: str) -> None:
        request_counts.start()
        self._config = config
        self._loop = _Loop()
        self._lock = threading.Lock()
        self._queues: dict[str, NatsWorkQueue] = {}
        self._buckets: dict[str, NatsStateStore] = {}
        self._views: dict[str, Future[Bus]] = {}
        self._readers: Readers | None = None
        self._scan_lock = threading.Lock()
        self._skipped_views: dict[str, tuple[Exception, float]] = {}
        self._open_causes: dict[str, set[str]] = {}
        self._serving = ThreadPoolExecutor(SERVE_WORKERS)
        self._served: list[Subscription] = []
        self._answers: set[Future[None]] = set()
        self._serve_timing = ServeTiming(SERVE_WORKERS)
        self._refusals = Refusals()
        client: Client | None = None
        try:
            client = Client()
            self._nc = self._loop.run(_first_connect(url, config, client))
            request_counts.attach(self._nc)
            reported = getattr(self._nc, "_error_cb", None)
            if reported is not None:
                self._nc._error_cb = self._refusals.recording(reported)  # pyright: ignore[reportPrivateUsage]
            self._js = self._nc.jetstream(prefix=nkey.api_name(config.credentials))
            if reported is not None:
                self._js._api_request = self._refusals.ending(self._js._api_request)  # pyright: ignore[reportPrivateUsage]
            event_stream, dead_stream = EVENT_STREAM, DEAD_STREAM
            if config.provision or not config.scoped:
                event_stream = self._loop.run(
                    root_stream(self._js, EVENT_STREAM, "AGENTIHOOKS_EVENTS", config.credentials)
                )
                dead_stream = self._loop.run(root_stream(self._js, DEAD_STREAM, "AGENTIHOOKS_DEAD", config.credentials))
            if config.provision:
                window = _seconds(config.dedupe_window_ms)
                self._loop.run(nats_replicas.raise_all(self._js, config.replicas))
                self._loop.run(nats_replicas.seal_all(self._js))
                self._loop.run(provision_events(self._js, event_stream, window, config.replicas))
                for name, subject in ((dead_stream, DEAD_SUBJECT), (LAB_STREAM, LAB_SUBJECT)):
                    self._loop.run(
                        nats_replicas.create(
                            self._js,
                            config.replicas,
                            name,
                            api.StreamConfig(subjects=[subject], duplicate_window=window),
                        )
                    )
                add_consumer = nats_replicas.opening(self._js.add_consumer)
                for durable, subject in LAB_DURABLES:
                    lab_consumer = _consumer_config(durable, subject, config.queue)
                    self._loop.run(add_consumer(LAB_STREAM, config=lab_consumer))
        except BaseException:
            if client is not None:
                self._loop.drop(client)
            self._loop.close()
            raise
        self._legacy_events = NatsEventLog(
            self._loop, self._js, config.queue, event_stream, config.provision, credentials=config.credentials
        )
        self._legacy_dead = NatsEventLog(
            self._loop, self._js, config.queue, dead_stream, config.provision, credentials=config.credentials
        )
        self.events = (
            RoutedLog(lambda swarm: self.for_swarm(swarm).events, lambda: self._logs("events"), config.queue)
            if config.scoped
            else self._legacy_events
        )
        self.dead = (
            RoutedLog(lambda swarm: self.for_swarm(swarm).dead, lambda: self._logs("dead"), config.queue)
            if config.scoped
            else self._legacy_dead
        )
        self.lab_heads = NatsEventLog(
            self._loop, self._js, config.queue, LAB_STREAM, config.provision, credentials=config.credentials
        )
        self._legacy_stops = self._legacy_events
        self.stops = (
            RoutedLog(lambda swarm: self.for_swarm(swarm).stops, lambda: self._logs("stops"), config.queue)
            if config.scoped
            else self._legacy_stops
        )

    def for_swarm(self, swarm: str) -> Bus:
        event_subject(swarm, "events")
        if self._loop.closed:
            raise BusClosed("bus is closed")
        if not self._config.scoped:
            return self
        return self._view(swarm).result(max(0, min(CALLS_UNTIL.get() - time.monotonic(), threading.TIMEOUT_MAX)))

    def _view(self, swarm: str) -> Future[Bus]:
        with self._lock:
            view = self._views.get(swarm)
            if view is None or view.done() and (view.cancelled() or view.exception() is not None):
                view = self._views[swarm] = Future[Bus]()
                threading.Thread(target=copy_context().run, args=(self._open_view, swarm, view), daemon=True).start()
        return view

    def _open_view(self, swarm: str, view: Future[Bus]) -> None:
        from .nats_scope import NatsScopedBus

        try:
            opened = NatsScopedBus(self, swarm)
            if self._readers is not None:
                opened.select_readers(self._readers)
            view.set_result(opened)
        except BaseException as error:
            view.set_exception(error)

    def _scan_swarms(self, swarms: list[str]) -> None:
        now = time.monotonic()
        pending: dict[str, Future[Bus]] = {}
        for swarm in swarms:
            failure = self._skipped_views.get(swarm)
            with self._lock:
                view = self._views.get(swarm)
            ready = view is not None and view.done() and view.exception() is None
            if ready or failure is None or now - failure[1] >= SWARM_RETRY_S:
                pending[swarm] = self._view(swarm)
        if pending:
            wait(pending.values(), timeout=max(0, CALLS_UNTIL.get() - time.monotonic()))
        for swarm, view in pending.items():
            error = view.exception() if view.done() else TimeoutError("no answer in time")
            if error is None:
                self._skipped_views.pop(swarm, None)
                self._open_causes.pop(swarm, None)
                continue
            if not isinstance(error, Exception):
                raise error
            reason = (
                "TimeoutError: no answer in time"
                if isinstance(error, TimeoutError)
                else f"{type(error).__name__}: {error}"
            )
            causes = self._open_causes.setdefault(swarm, set())
            if reason not in causes:
                causes.add(reason)
                print(f"hub: swarm {swarm!r} skipped: {reason}", file=sys.stderr, flush=True)
            self._skipped_views[swarm] = (error, time.monotonic())
        if swarms and all(swarm in self._skipped_views for swarm in swarms):
            raise self._skipped_views[swarms[0]][0]

    def reconcile_event_age(self, age: float | None = EVENTS_MAX_AGE_S) -> dict[str, str]:
        from .nats_scope import reconcile_event_age

        try:
            failed = self._loop.run(reconcile_event_age(self._js, age))
        except Exception as error:
            failed = {"inventory": f"{type(error).__name__}: {error}"}
        for name, reason in failed.items():
            _log.warning("hub: event age unchanged for %s: %s", name, reason)
        return failed

    def reconcile_marks_age(self, age: float | None = HANDLED_MARKS_MAX_AGE_S) -> dict[str, str]:
        try:
            failed = self._loop.run(reconcile_marks_age(self._js, age))
        except Exception as error:
            failed = {"inventory": f"{type(error).__name__}: {error}"}
        for name, reason in failed.items():
            _log.warning("hub: handled marks age unchanged for %s: %s", name, reason)
        return failed

    def marks_age_status(self) -> dict[str, float | int | str]:
        request = cast(Callable[..., Awaitable[dict[str, Any]]], getattr(self._js, "_api_request"))
        info = self._loop.run(request(f"{nkey.api_name(self._config.credentials)}.STREAM.INFO.{MARKS_STREAM}"))
        state = info["state"]
        return {
            "age_s": float(info["config"].get("max_age") or 0) / 1_000_000_000,
            "messages": int(state["messages"]),
            "oldest": str(state.get("first_ts", "unknown")) if state["messages"] else "empty",
        }

    def reader_position_counts(self) -> dict[str, int]:
        from .nats_readers import position_counts

        return self._loop.run(position_counts(self._js))

    def swarm_state(self, swarm: str, bucket: str) -> StateStore:
        """One state store of ``swarm`` for a caller with little time, opened without the swarm's view."""
        from .nats_state import ScopedStateStore

        return ScopedStateStore(self, swarm, bucket) if self._config.scoped else self.state(bucket)

    def select_swarms(self, source: Callable[[list[str]], Mapping[str, str | None]], durables: tuple[str, ...]) -> None:
        self._readers = Readers(
            self._loop.run, self._js, self.state("hub-versions"), source, durables, self.state("hub-leases")
        )

    def _selected(self, swarms: list[str]) -> list[str]:
        if self._readers is None:
            return swarms
        active = self._readers.select(swarms)
        with self._lock:
            for swarm in set(self._views).difference(active):
                self._views.pop(swarm)
        return active

    def open_swarms(self, within_s: float) -> dict[str, str]:
        """Open the view of every swarm of the account, OPEN_WORKERS side by side and all within one deadline, so a
        first read finds them open. Returns why each swarm that stayed closed did; the next read tries it again."""
        from .nats_scope import discover_swarms

        if not self._config.provision:
            return {}
        until = time.monotonic() + within_s
        closed: dict[str, str] = {}

        def opened(swarm: str) -> None:
            with calls_within(until - time.monotonic()):
                try:
                    self.for_swarm(swarm)
                except Exception as error:
                    closed[swarm] = f"{type(error).__name__}: {str(error) or 'no answer in time'}"

        with calls_within(within_s):
            swarms = self._selected(self._loop.run(discover_swarms(self._js)))
        with ThreadPoolExecutor(OPEN_WORKERS) as pool:
            list(pool.map(opened, swarms))
        return closed

    def refused(self) -> str:
        """What the server last refused this connection, or empty text."""
        return self._refusals.newest()

    def consumer_info(self, durable: str, swarm: str | None = None) -> api.ConsumerInfo | None:
        streams = (
            (legacy_stream_name(swarm, "EVENTS"), stream_name(swarm, "EVENTS"))
            if swarm is not None
            else ("AGENTIHOOKS_EVENTS", EVENT_STREAM)
        )
        for stream in streams:
            try:
                self._loop.run(self._js.stream_info(stream))
            except NotFoundError:
                continue
            name = self._loop.run(existing_consumer(self._js, stream, consumer_name(durable), durable))
            try:
                return self._loop.run(self._js.consumer_info(stream, name))
            except NotFoundError:
                return None
        return None

    def _logs(self, kind: str) -> list[EventLog]:
        from .nats_scope import discover_swarms

        if self._config.provision:
            swarms = self._loop.run(discover_swarms(self._js))
            with calls_within(SWARM_SELECT_S):
                swarms = self._selected(swarms)
            with self._scan_lock, calls_within(SWARM_OPEN_S):
                self._scan_swarms(swarms)
        with self._lock:
            legacy = [getattr(self, f"_legacy_{kind}")] if self._config.provision else []
            return legacy + [
                getattr(view.result(timeout=0), kind)
                for view in self._views.values()
                if view.done() and view.exception() is None
            ]

    def queue(self, name: str, policy: QueuePolicy) -> WorkQueue:
        if self._config.scoped:
            parts = name.split(".")
            if len(parts) != 4 or parts[0] != PREFIX or parts[2] != "ready":
                raise ValueError("select a swarm before opening a scoped queue")
            return self.for_swarm(parts[1]).queue(name, policy)
        with self._lock:
            queue = self._queues.get(name)
            if queue is None:
                queue = self._queues[name] = NatsWorkQueue(self._loop, self._js, name, policy, self._config)
            elif queue.policy != policy:
                raise ValueError(f"work queue {name!r} already has another policy")
            return queue

    def state(self, bucket: str, fleet: bool = False) -> NatsStateStore:
        """A root KV state store; a fleet store names grant refusals and refuses values it could not reclaim."""
        if self._config.scoped and not self._config.provision:
            raise PermissionError("select a swarm before opening scoped state")
        with self._lock:
            store = self._buckets.get(bucket)
            if store is None:
                config = self._config
                store = self._buckets[bucket] = NatsStateStore(
                    self._loop,
                    self._js,
                    bucket,
                    config.provision,
                    config.counts(bucket),
                    self._refusals if fleet else None,
                    purges(config.credentials, bucket) if fleet else True,
                )
            return store

    def serve(
        self,
        subject: str,
        queue: str,
        handler: Callable[[str, bytes], bytes],
        wait_ms: int | None = None,
        refusal: Callable[[str, bytes, PayloadTooLarge], bytes] | None = None,
    ) -> None:
        """Answer each request on one of the bus's SERVE_WORKERS serve threads, because nats-py awaits the callbacks of
        one subscription one at a time and an awaited handler would hold every later request on the subject behind a
        slow one; with wait_ms, a request that waited that long since it arrived is dropped unanswered, because its
        requester stopped waiting and its handler would claim for nobody. A reply over the server limit goes
        compressed, and one that does not fit even so is answered by refusal with the request's subject and data, or
        logged and dropped with no refusal."""

        def answer(msg: Msg, received_ns: int) -> None:
            waited = (time.monotonic_ns() - received_ns) // 1_000_000
            with self._serve_timing.request(msg.subject, waited):
                if wait_ms is not None and waited >= wait_ms:
                    print(
                        f"bus: dropped a request on {msg.subject!r} after it waited {waited} ms in the serve queue, "
                        f"past its requester's {wait_ms} ms wait",
                        file=sys.stderr,
                    )
                    return
                token = SERVE_WAITED_MS.set(waited)
                try:
                    reply = handler(msg.subject, msg.data)
                    refused = functools.partial(refusal, msg.subject, msg.data) if refusal else None
                    self._loop.run(msg.respond(nats_payload.fitted(self._nc, msg.reply, reply, refused)))
                except Exception as error:
                    self._loop.run(_unreported(error))
                finally:
                    SERVE_WAITED_MS.reset(token)

        async def respond(msg: Msg) -> None:
            taken = self._serving.submit(answer, msg, time.monotonic_ns())
            self._answers.add(taken)
            taken.add_done_callback(self._answers.discard)

        self._served.append(self._loop.run(self._nc.subscribe(subject, queue=queue, cb=respond)))
        self._loop.run(self._nc.flush())

    def stop_serving(self) -> None:
        """Take no further request, so another member of each queue group gets it; those already sent here are kept."""
        served, self._served = self._served, []

        async def drained() -> None:
            async with asyncio.timeout(STOP_SERVING_S):
                await asyncio.gather(*(subscription.drain() for subscription in served))

        self._loop.run(drained())

    def finish_serving(self, within_s: float) -> int:
        """Wait at most WITHIN_S for the answers to the requests already taken; how many are still open then."""
        _, still_open = wait(list(self._answers), within_s)
        self._loop.run(self._nc.flush(STOP_SERVING_S))
        return len(still_open)

    def request(self, subject: str, data: bytes, timeout_ms: int) -> bytes:
        nats_payload.validate(self._nc, subject, data)
        try:
            return nats_payload.expanded(
                self._loop.run(self._nc.request(subject, data, timeout=_seconds(timeout_ms))).data
            )
        except NoRespondersError:
            raise TimeoutError(f"{NO_RESPONDERS} {subject!r}") from None
        except FetchTimeout:
            raise TimeoutError(f"request to {subject!r} timed out after {timeout_ms} ms") from None

    def migrate_state(self, swarm: str, bucket: str, keys: list[str]) -> None:
        from .nats_migration import migrate_state

        migrate_state(self, swarm, bucket, keys)

    def migrate_queue(self, swarm: str, name: str, policy: QueuePolicy) -> None:
        from .nats_migration import migrate_queue

        migrate_queue(self, swarm, name, policy)

    def migrate_dead(self, swarm: str) -> None:
        from .nats_migration import migrate_dead

        migrate_dead(self, swarm)

    def close(self) -> None:
        """End the connection of this process; a forked child leaves the one it inherited to its parent."""
        if self._loop.inherited:
            return
        with self._lock:
            try:
                if not self._loop.closed:
                    self._loop.run(self._nc.close())
            finally:
                self._serving.shutdown(wait=False, cancel_futures=True)
                self._loop.close()


def open_bus(config: BusConfig) -> NatsBus:
    return NatsBus(config, config.url or DEFAULT_URL)
