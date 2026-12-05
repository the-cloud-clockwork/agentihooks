"""The master launch lock of a swarm: one Redis key set if absent with a lease. Every master starter takes it before it
reads who holds the master seats and keeps it through the launch, so two starters in the same minute never both start
a master; a starter that dies mid launch frees it when the lease ends."""

import threading
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

KEY = "master-launch-lock"
LEASE_MS = 5 * 60 * 1000
RENEW_S = 60
MINUTE_S = 60
HELD = "the master launch lock of swarm {slug} is held by {holder}, so no second master starts"
EXPIRED = "a starter whose lease just ended"


def key(store: Any, slug: str) -> str:
    """The Redis key of swarm ``slug``'s master launch lock."""
    return store.key(slug, KEY)


def launch_bound_s() -> float:
    """The longest a master launch may take: the larger spawn ceiling a front door master launch can take, ordinary
    or on the master login route, plus a minute for the steps master up runs around the spawn."""
    from scripts.master_login_chain import BUDGET
    from scripts.swarm.runtime import SPAWN_TIMEOUT_S

    return max(SPAWN_TIMEOUT_S, BUDGET.spawn) + MINUTE_S


@contextmanager
def held(store: Any, slug: str, starter: str) -> Generator[str]:
    """Hold swarm ``slug``'s master launch lock for ``starter`` while the block runs, renewing its lease while the
    launch runs so a slow launch keeps it to its end. Yields an empty string when it took the lock, else the refusal
    naming the starter that holds it; releases only the lock this call took."""
    token = f"{starter} {uuid.uuid4().hex}"
    if not store.redis.set(key(store, slug), token, nx=True, px=LEASE_MS):
        found = store.redis.get(key(store, slug))
        yield HELD.format(slug=slug, holder=found.rpartition(" ")[0] if found else EXPIRED)
        return
    stop = threading.Event()
    renewer = threading.Thread(target=_renewing, args=(store, key(store, slug), token, stop), daemon=True)
    renewer.start()
    try:
        yield ""
    finally:
        stop.set()
        renewer.join()
        _release(store, key(store, slug), token)


def _renewing(store: Any, name: str, token: str, stop: threading.Event) -> None:
    """Reset the lease at ``name`` every RENEW_S seconds until ``stop`` is set or the lock no longer holds ``token``;
    a Redis error skips that one renewal, so a slow Redis never ends the renewing."""
    from redis.exceptions import RedisError

    while not stop.wait(RENEW_S):
        try:
            if not _renew(store, name, token):
                return
        except RedisError:
            continue


def _renew(store: Any, name: str, token: str) -> bool:
    """Reset the lease at ``name`` while it still holds ``token``; False once the lock changed hands or ended."""
    from redis.exceptions import WatchError

    with store.redis.pipeline() as pipe:
        try:
            pipe.watch(name)
            if pipe.get(name) != token:
                return False
            pipe.multi()
            pipe.pexpire(name, LEASE_MS)
            pipe.execute()
        except WatchError:
            return False
    return True


def _release(store: Any, name: str, token: str) -> None:
    """Delete the lock at ``name`` only while it still holds ``token``."""
    from redis.exceptions import WatchError

    with store.redis.pipeline() as pipe:
        try:
            pipe.watch(name)
            if pipe.get(name) == token:
                pipe.multi()
                pipe.delete(name)
                pipe.execute()
        except WatchError:
            return
