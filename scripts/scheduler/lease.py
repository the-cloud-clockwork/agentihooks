import json
import math
import socket
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from threading import Event, Thread
from typing import Any

from scripts.events.bus import StateConflict, StateStore

LEASE_SECONDS = 90
RENEW_SECONDS = 10
WAIT_POLL_S = 0.1
WRITE_TRIES = 64


class LostLock(RuntimeError):
    """The dispatch lease this scheduler held expired or passed to another holder."""


class Busy(RuntimeError):
    """Another scheduler holds a live dispatch lease on this machine."""


@dataclass(frozen=True)
class Holder:
    """Who holds a lease: the machine, and the seat whose duties its document serves, empty for a machine's own."""

    machine: str
    seat: str = ""


@dataclass
class Lease:
    name: str
    token: str


def _document(state: StateStore, name: str) -> tuple[dict, int | None]:
    entry = state.get(name)
    if entry is None:
        return {}, None
    return (json.loads(entry.value) if entry.value else {}), entry.revision


def _write(state: StateStore, name: str, document: dict, revision: int | None) -> None:
    value = json.dumps(document, sort_keys=True).encode()
    if revision is None:
        state.create(name, value)
    else:
        state.update(name, value, revision)


def holds(document: dict, lease: Lease, now: float) -> bool:
    held = document.get("lease")
    return held is not None and held["token"] == lease.token and held["expires"] > now


def check(document: dict, lease: Lease, now: float | None = None) -> None:
    if not holds(document, lease, time.time() if now is None else now):
        raise LostLock("scheduler lost its dispatch lock")


def _named(row: dict[str, Any]) -> dict[str, str]:
    """The holder a lease record names; one written before holders were named gives an empty machine and seat."""
    return {"machine": row.get("machine", ""), "seat": row.get("seat", "")}


def held_by(document: dict[str, Any], now: float) -> dict[str, Any]:
    """Who holds the document's lease and until when, else who held it last and when it ended."""
    lease, last = document.get("lease"), document.get("last_lease")
    if lease:
        return {"state": "held" if lease["expires"] > now else "expired", **_named(lease), "until": lease["expires"]}
    if last:
        return {"state": "released", **_named(last), "at": last["at"]}
    return {"state": "none", "machine": "", "seat": ""}


def _change(state: StateStore, name: str, change) -> None:
    for _ in range(WRITE_TRIES):
        document, revision = _document(state, name)
        if change(document) is False:
            return
        try:
            _write(state, name, document, revision)
            return
        except StateConflict:
            continue
    raise StateConflict(f"scheduler lease {name!r} kept changing")


def acquire(state: StateStore, name: str, *, now: float | None = None, holder: Holder | None = None) -> Lease:
    now = time.time() if now is None else now
    lease = Lease(name, uuid.uuid4().hex)
    named = asdict(holder or Holder(socket.gethostname()))

    def take(document: dict[str, Any]) -> None:
        held = document.get("lease")
        if held is not None and held["expires"] > now:
            raise Busy("another scheduler is dispatching on this machine")
        document["lease"] = {"token": lease.token, "expires": now + LEASE_SECONDS, **named}

    _change(state, name, take)
    return lease


def verify_lease(state: StateStore, lease: Lease, *, now: float | None = None) -> None:
    check(_document(state, lease.name)[0], lease, now)


def renew(state: StateStore, lease: Lease, *, now: float | None = None) -> None:
    """Extend the lease from the time of each write attempt, so a slow retry never writes an expiry already spent."""

    def extend(document: dict) -> None:
        stamp = time.time() if now is None else now
        check(document, lease, stamp)
        document["lease"] = {**document["lease"], "expires": stamp + LEASE_SECONDS}

    _change(state, lease.name, extend)


def release(state: StateStore, lease: Lease) -> None:
    def drop(document: dict[str, Any]) -> bool | None:
        if not holds(document, lease, -math.inf):
            return False
        document["last_lease"] = {**_named(document.pop("lease")), "at": time.time()}

    _change(state, lease.name, drop)


def _renew(state: StateStore, lease: Lease, stopped: Event) -> None:
    """Renew until stopped or the lease is lost; a conflicted or unanswered renewal is tried again on the next beat."""
    from scripts.events import state as backends

    while not stopped.wait(RENEW_SECONDS):
        try:
            renew(state, lease)
        except LostLock:
            return
        except backends.unavailable() as exc:
            print(f"scheduler lease renewal retries next beat: {type(exc).__name__}: {exc}", file=sys.stderr)


@contextmanager
def renewed(state: StateStore, lease: Lease) -> Iterator[None]:
    """Renew lease every RENEW_SECONDS until the block ends, however long it takes."""
    stopped = Event()
    worker = Thread(target=_renew, args=(state, lease, stopped), daemon=True)
    worker.start()
    try:
        yield
    finally:
        stopped.set()
        worker.join()


@contextmanager
def dispatch_lock(state: StateStore, name: str, holder: Holder | None = None) -> Iterator[Lease]:
    lease = acquire(state, name, holder=holder)
    try:
        with renewed(state, lease):
            yield lease
    finally:
        release(state, lease)


@contextmanager
def held(state: StateStore, name: str, wait_s: float, holder: Holder | None = None) -> Iterator[Lease]:
    deadline = time.monotonic() + wait_s
    while True:
        try:
            lease = acquire(state, name, holder=holder)
            break
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(WAIT_POLL_S)
    try:
        yield lease
    finally:
        release(state, lease)
