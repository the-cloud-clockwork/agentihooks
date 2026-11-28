from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .config import QueuePolicy
from .envelope import Envelope

SERVE_WAITED_MS: ContextVar[int] = ContextVar("serve_waited_ms", default=0)


class StateConflict(Exception):
    pass


class PayloadTooLarge(ValueError):
    """The bus refused a message larger than its server limit; sending it again can never succeed."""


class NoStream(Exception):
    """No stream takes the subject a message was published on; sending it again fails until a stream takes it."""


@dataclass(frozen=True)
class StateEntry:
    key: str
    value: bytes
    revision: int


@dataclass(frozen=True)
class Backlog:
    """The events a durable consumer has not acknowledged: how many, and the envelope time of the oldest."""

    count: int = 0
    oldest: int | None = None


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


@runtime_checkable
class EventLog(Protocol):
    def publish(self, subject: str, event: Envelope) -> bool: ...

    def consumer(self, durable: str, subject: str, policy: QueuePolicy | None = None) -> Consumer: ...

    def backlog(self, durable: str) -> Backlog:
        """The events the durable consumer ``durable`` has not acknowledged, empty when it does not exist."""
        ...


@runtime_checkable
class WorkQueue(Protocol):
    def offer(self, event: Envelope) -> bool: ...

    def take(self, timeout_ms: int) -> Delivery | None: ...

    def withdraw(self, stale: Callable[[Envelope], bool]) -> int:
        """Removes every offer still on the queue, taken but unsettled or not, that ``stale`` names and returns how
        many it removed."""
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
