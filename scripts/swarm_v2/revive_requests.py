"""Master revives handed to the controller that leads a swarm from another host: one request per master seat, served by
its next pass, which a new request starts at once."""

from collections.abc import Iterable
from typing import Any

from scripts.swarm.store import RedisStore

KEY = "master-revive"
KEPT_MS = 30 * 60_000


def ask(store: RedisStore, slug: str, address: str, now_ms: int) -> None:
    """Store the revive request of a master seat, in place of one that still waits there."""
    client: Any = store.redis
    client.hset(store.key(slug, KEY), address, str(now_ms))


def take(store: RedisStore, slug: str, now_ms: int) -> list[str]:
    """The master seat addresses whose revive was asked, each request deleted; one older than its life is dropped."""
    client: Any = store.redis
    found: dict[str, str] = client.hgetall(store.key(slug, KEY))
    if found:
        client.hdel(store.key(slug, KEY), *found)
    return sorted(address for address, at in found.items() if now_ms - int(at) < KEPT_MS)


def fresh(store: RedisStore, slugs: Iterable[str], seen: set[tuple[str, str, str]]) -> bool:
    """Whether a request that is not in ``seen`` waits in one of the swarms; ``seen`` then holds those waiting now."""
    client: Any = store.redis
    found = {(slug, *request) for slug in slugs for request in client.hgetall(store.key(slug, KEY)).items()}
    new = bool(found - seen)
    seen.clear()
    seen.update(found)
    return new
