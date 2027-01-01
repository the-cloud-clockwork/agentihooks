import time
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .config import QueuePolicy
from .envelope import Envelope

SERVE_WAITED_MS: ContextVar[int] = ContextVar("serve_waited_ms", default=0)
CALLS_UNTIL: ContextVar[float] = ContextVar("calls_until", default=float("inf"))
AGAIN_UNTIL: ContextVar[float] = ContextVar("again_until", default=float("inf"))
NO_RESPONDERS = "no responders for"


@contextmanager
def calls_within(seconds: float) -> Generator[None, None, None]:
    """Gives all bus calls this thread makes inside one deadline to share, never later than the one around it; a call
    past it is refused unsent."""
    token = CALLS_UNTIL.set(min(CALLS_UNTIL.get(), time.monotonic() + seconds))
    try:
        yield
    finally:
        CALLS_UNTIL.reset(token)


@contextmanager
def again_within(seconds: float) -> Generator[None, None, None]:
    """Has no bus call this thread makes inside asked again once seconds are over; the call itself keeps its limit."""
    token = AGAIN_UNTIL.set(min(AGAIN_UNTIL.get(), time.monotonic() + seconds))
    try:
        yield
    finally:
        AGAIN_UNTIL.reset(token)


class StateConflict(Exception):
    pass


class StateRefused(Exception):
    """The bus refused this credential a state bucket subject; no retry clears it until the grant changes."""


class BusClosed(RuntimeError):
    """The bus was closed, so it takes no more calls."""


class CallRanOut(TimeoutError):
    """A call had no end within its limit, or was not sent because the deadline its calls share had passed. It goes by
    the name of the timeout it is: lines, reports and counts name a failure by its class."""


CallRanOut.__name__ = TimeoutError.__name__


class PayloadTooLarge(ValueError):
    """The bus refused a message larger than its server limit; sending it again can never succeed."""


class NoStream(Exception):
    """No stream takes the subject a message was published on; sending it again fails until a stream takes it."""


def unheard(error: TimeoutError) -> bool:
    """Whether a request ended because nobody serves its subject, so no handler saw it."""
    return str(error).startswith(NO_RESPONDERS)


@dataclass(frozen=True)
class StateEntry:
    key: str
    value: bytes
    revision: int


@runtime_checkable
class Delivery(Protocol):
    event: Envelope
    attempt: int

    def ack(self) -> None: ...

    def nak(self, delay_ms: int = 0) -> None: ...

    def term(self) -> None: ...


@runtime_checkable
class Consumer(Protocol):
    @property
    def created(self) -> int | None:
        """Wall clock epoch milliseconds at which the durable consumer was created, or None when unknown."""

    def fetch(self, batch: int, timeout_ms: int) -> list[Delivery]: ...


class ReadyConsumer(Consumer, Protocol):
    def ready(self, batch: int, timeout_ms: int) -> list[Delivery]: ...

    def start_ready(self, batch: int, timeout_ms: int) -> Future[list[Delivery]]: ...


@runtime_checkable
class EventLog(Protocol):
    def publish(self, subject: str, event: Envelope) -> bool: ...

    def consumer(self, durable: str, subject: str, policy: QueuePolicy | None = None) -> Consumer: ...


@runtime_checkable
class WorkQueue(Protocol):
    def offer(self, event: Envelope, copy: str = "") -> bool:
        """Queues ``event`` unless its message id came inside the dedupe window; that id is ``copy``, as ``recall``
        named it, or the event's own."""
        ...

    def take(self, timeout_ms: int) -> Delivery | None: ...

    def withdraw(self, stale: Callable[[Envelope], bool]) -> int:
        """Removes every offer still on the queue, taken but unsettled or not, that ``stale`` names, asked last offer
        first, and returns how many it removed."""
        ...

    def recall(self, moving: Callable[[Envelope, bool], bool]) -> dict[str, str]:
        """Removes every offer ``moving`` names, asked last offer first with whether a consumer has taken the offer,
        to be offered again. Returns by the id of each removed offer the message id its copy goes out under, which the
        dedupe window has not seen, or an empty one when a consumer had taken it, so the window still guards it."""
        ...

    def release(self, delivery: Delivery, delay_ms: int) -> None:
        """Returns ``delivery`` to the queue after ``delay_ms`` without spending one of its deliveries, so its next
        delivery comes at the attempt this one had."""
        ...


@runtime_checkable
class StateStore(Protocol):
    def get(self, key: str) -> StateEntry | None: ...

    def get_many(self, keys: list[str]) -> list[StateEntry | None]: ...

    def create(self, key: str, value: bytes) -> int: ...

    def update(self, key: str, value: bytes, revision: int) -> int: ...

    def delete(self, key: str, revision: int) -> int: ...

    def watch(self, key: str, from_revision: int = 0) -> Iterator[StateEntry]: ...


@runtime_checkable
class Bus(Protocol):
    events: EventLog
    dead: EventLog
    stops: EventLog
    lab_heads: EventLog

    def queue(self, name: str, policy: QueuePolicy) -> WorkQueue: ...

    def state(self, bucket: str) -> StateStore: ...

    def for_swarm(self, swarm: str) -> "Bus": ...

    def close(self) -> None: ...


@runtime_checkable
class OpensSwarms(Protocol):
    def open_swarms(self, within_s: float) -> dict[str, str]:
        """Opens every swarm's view within ``within_s`` seconds and returns why each that stayed closed did."""
        ...


@runtime_checkable
class OpensOneStore(Protocol):
    def swarm_state(self, swarm: str, bucket: str) -> StateStore:
        """One state store of ``swarm`` without its view, which first asks the server for the names of the swarm's
        event and dead letter streams."""
        ...


@runtime_checkable
class BoundedStateReader(Protocol):
    def get_bounded(self, key: str, max_bytes: int) -> StateEntry | None: ...
