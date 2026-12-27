import os
import socket
import threading
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import Any, TypeVar

from scripts.swarm import fencing as document
from scripts.swarm import tenure
from scripts.swarm.store import RedisStore, SwarmError

TICK_MS = 60_000
TICK_REFUSAL = "AGENTIHOOKS_CONTROLLER_TICK_SECONDS must be at least 1 second"
STALE = document.STALE
EPOCH = ContextVar("controller_epoch", default=None)
T = TypeVar("T")


def tick_ms() -> int:
    seconds = os.environ.get("AGENTIHOOKS_CONTROLLER_TICK_SECONDS")
    if not seconds:
        return TICK_MS
    try:
        ms = round(float(seconds) * 1000)
    except (ValueError, OverflowError) as exc:
        raise SwarmError(TICK_REFUSAL) from exc
    if ms < 1000:
        raise SwarmError(TICK_REFUSAL)
    return ms


def ttl_ms() -> int:
    return 3 * tick_ms()


def beat_s() -> float:
    return tick_ms() / 1000


class LeaseUnavailable(SwarmError):
    """The hosted controller lease could not be reached or failed on the server; the lease itself was not refused."""


@dataclass(frozen=True)
class Lease:
    owner: str
    epoch: int
    expires_at: int


def now_ms(store: RedisStore) -> int:
    return document.now_ms()


def _recorded(doc: dict) -> Lease | None:
    return Lease(**doc["lease"]) if doc["lease"] else None


def _live(doc: dict, at: int) -> Lease | None:
    held = _recorded(doc)
    return held if held and held.expires_at > at else None


def _hold(doc: dict, held: Lease) -> Lease:
    doc["lease"] = asdict(held)
    doc["epoch"] = held.epoch
    doc["legacy_owner"] = ""
    return held


def current(store: RedisStore, slug: str) -> Lease | None:
    cheap = document.read_lease(store, slug)
    return _live(cheap if cheap is not None else document.read(store, slug), now_ms(store))


def acquire(store: RedisStore, slug: str, owner: str) -> Lease | None:
    from scripts.swarm.commands import hive_id

    host = store.redis.get(store.key(slug, "controller-host"))
    if host and host != owner:
        return None
    hostname = socket.gethostname() if owner == hive_id() else owner

    def take(doc: dict[str, Any]) -> Any:
        at, held, legacy = now_ms(store), _recorded(doc), doc["legacy_owner"]
        if held and held.expires_at > at:
            if held.owner not in (owner, hostname):
                return None
            epoch, keeper = held.epoch, owner
        else:
            epoch = doc["epoch"] + 1
            keeper = legacy if legacy and held is None and legacy != hostname else owner
            doc["leader_changes"] += 1
        renewed = _hold(doc, Lease(keeper, epoch, at + ttl_ms()))
        return renewed if keeper == owner else None

    return document.write(store, slug, take)


def led_elsewhere(store: RedisStore, slug: str) -> str:
    """The other host that keeps this one from the controller lease, '' when this one may take it. Reads only."""
    from scripts.swarm.commands import hive_id

    client: Any = store.redis
    host: str | None = client.get(store.key(slug, "controller-host"))
    if host:
        return host if host != hive_id() else ""
    held = current(store, slug)
    return held.owner if held and held.owner not in (hive_id(), socket.gethostname()) else ""


def _stale(live: Lease | None, held: Lease | int) -> bool:
    if isinstance(held, Lease):
        return live is None or (live.owner, live.epoch) != (held.owner, held.epoch)
    return live is None or live.epoch != held


def _check(doc: dict, at: int, held: Lease | int) -> None:
    if _stale(_live(doc, at), held):
        raise SwarmError(STALE)


def stale(store: RedisStore, slug: str, held: Lease | int) -> bool:
    """Whether held, a lease or its epoch, is no longer the live controller lease, read cheaply."""
    return _stale(current(store, slug), held)


def fenced(store: RedisStore, slug: str, held: Lease | int | None, change: Callable[[dict], T]) -> T:
    """Commits change only while held, a lease or its epoch, is the live controller lease; None writes unfenced."""
    if held is None:
        return document.write(store, slug, change)

    def guarded(doc: dict[str, Any]) -> Any:
        _check(doc, now_ms(store), held)
        return change(doc)

    return document.write(store, slug, guarded, held)


def require(store: RedisStore, slug: str, held: Lease) -> None:
    live = current(store, slug)
    if live is None or (live.owner, live.epoch) != (held.owner, held.epoch):
        raise SwarmError(STALE)


def renew(store: RedisStore, slug: str, held: Lease) -> Lease:
    cheap = document.read_lease(store, slug)
    if cheap is not None:
        at = now_ms(store)
        _check(cheap, at, held)
        live = _recorded(cheap)
        assert live is not None
        if live.expires_at - at >= ttl_ms() - tick_ms():
            return live

    def extend(doc: dict[str, Any]) -> Any:
        at = now_ms(store)
        _check(doc, at, held)
        live = _recorded(doc)
        assert live is not None
        if live.expires_at - at >= ttl_ms() - tick_ms():
            return live
        doc["lease"] = asdict(Lease(held.owner, held.epoch, at + ttl_ms()))
        return Lease(**doc["lease"])

    return document.write(store, slug, extend)


def beat(store: RedisStore, slug: str, held: Lease, stop: threading.Event) -> None:
    while not stop.is_set():
        if stop.wait(beat_s()):
            return
        try:
            renew(store, slug, held)
        except LeaseUnavailable:
            continue
        except SwarmError:
            return
        except document.unavailable():
            continue


@contextmanager
def kept(store: RedisStore, slug: str, held: Lease) -> Iterator[None]:
    stop = threading.Event()
    from contextvars import copy_context

    with tenure.into(None):
        beating = threading.Thread(target=copy_context().run, args=(beat, store, slug, held, stop))
    beating.start()
    try:
        yield
    finally:
        stop.set()
        beating.join()


def require_epoch(store: RedisStore, slug: str, epoch: int) -> None:
    live = current(store, slug)
    if live is None or live.epoch != epoch:
        raise SwarmError(STALE)


@contextmanager
def fencing(epoch: int | None) -> Iterator[None]:
    token = EPOCH.set(epoch)
    try:
        yield
    finally:
        EPOCH.reset(token)


PASS: ContextVar[tuple[RedisStore, str, int] | None] = ContextVar("controller_pass", default=None)


def epoch_for(slug: str) -> int | None:
    """The controller epoch a ledger write to slug carries: the fencing epoch in scope, else the pass's own epoch
    for its swarm and the live owner's epoch for another swarm, else none."""
    if (epoch := EPOCH.get()) is not None:
        return epoch
    held = PASS.get()
    if held is None:
        return None
    store, own, epoch = held
    if slug == own:
        return epoch
    owner = current(store, slug)
    return owner.epoch if owner else None


@contextmanager
def held_pass(store: RedisStore, slug: str, held: Lease) -> Generator[None]:
    """Hold the lease for one pass: renew it once, keep one beat for the whole pass and fence its ledger writes."""
    renew(store, slug, held)
    token = PASS.set((store, slug, held.epoch))
    try:
        with kept(store, slug, held):
            yield
    finally:
        PASS.reset(token)


def release(store: RedisStore, slug: str, held: Lease) -> bool:
    def drop(doc: dict[str, Any]) -> Any:
        _check(doc, now_ms(store), held)
        doc["lease"] = None
        return True

    try:
        return document.write(store, slug, drop)
    except SwarmError:
        return False
