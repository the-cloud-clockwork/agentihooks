import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypedDict

from scripts.events import state
from scripts.events.bus import StateConflict
from scripts.hive import hive_state, registry
from scripts.inbox.receipts import InboxContention
from scripts.storage.errors import StoreGone, StoreRefused, StoreSilent
from scripts.swarm import name_state


def lost() -> tuple[type[Exception], ...]:
    """The errors of a Redis or a message server that is unavailable, timed out or lost the connection."""
    silent = (StoreGone, StoreSilent, ConnectionError, TimeoutError)
    try:
        from nats import errors
        from nats.js.errors import NoStreamResponseError, ServiceUnavailableError
    except ImportError:
        return silent
    return (
        *silent,
        errors.ConnectionClosedError,
        errors.ConnectionReconnectingError,
        errors.NoRespondersError,
        errors.NoServersError,
        errors.OutboundBufferLimitError,
        errors.StaleConnectionError,
        NoStreamResponseError,
        ServiceUnavailableError,
    )


def reopen(error: Exception) -> None:
    """Drops the kept message server stores once their client closed for good, so the next step opens new ones."""
    try:
        from nats.errors import ConnectionClosedError
    except ImportError:
        return
    if isinstance(error, ConnectionClosedError):
        for kept in (state, hive_state, name_state):
            kept.forget()


class Failure(TypedDict):
    step: str
    error: str
    count: int


@dataclass
class RecoveryWait:
    stop: threading.Event
    deadline: float


@dataclass
class WriteFailures:
    active: dict[str, Failure] = field(default_factory=dict)
    dirty: bool = False
    transport: Exception | None = None

    def step(self, name: str, action: Callable[[], None], recovery: RecoveryWait | None = None) -> bool:
        self.transport = None
        try:
            action()
        except (StoreRefused, StateConflict, InboxContention, *lost()) as exc:
            self.settle(name, exc)
            if isinstance(exc, lost()):
                self.transport = exc
            else:
                print(f"hive {name} failed ({_detail(exc)}); skipping this step", file=sys.stderr)
            if recovery is not None:
                recovery.stop.wait(max(0, recovery.deadline - time.monotonic()))
            return False
        self.settle(name, None)
        return True

    def settle(self, name: str, error: Exception | None) -> None:
        if error is None:
            if self.active.pop(name, None) is not None:
                self.dirty = True
            return
        previous = self.active.get(name)
        self.active[name] = {
            "step": name,
            "error": _detail(error),
            "count": previous["count"] + 1 if previous else 1,
        }
        self.dirty = True

    def publish(self, redis: Any, local_id: str) -> None:
        if not self.dirty:
            return
        try:
            registry.beat(redis, local_id, {"daemon_write_failures": list(self.active.values())})
        except (StoreRefused, StateConflict) as exc:
            print(f"hive failure report failed ({_detail(exc)}); retrying next beat", file=sys.stderr)
        else:
            self.dirty = False


def _detail(exc: Exception) -> str:
    return "; ".join((f"{type(exc).__name__}: {exc}", *getattr(exc, "__notes__", ())))
