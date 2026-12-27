"""Master revives handed to the controller that leads a swarm from another host: one request per master seat, served by
its next pass, which a new request starts at once."""

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from scripts.inbox.record_step import step
from scripts.swarm.store import RedisStore

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

KEY = "master-revive"
KEPT_MS = 30 * 60_000


def ask(store: RedisStore, slug: str, address: str, now_ms: int) -> None:
    """Store the revive request of a master seat, in place of one that still waits there."""
    client: Any = store.redis
    client.hset(store.key(slug, KEY), address, str(now_ms))


def waiting(store: RedisStore, slug: str, now_ms: int) -> dict[str, str]:
    """The master seat addresses whose revive was asked, in order, with the time each was asked; one older than its
    life is dropped."""
    client: Any = store.redis
    found: dict[str, str] = client.hgetall(store.key(slug, KEY))
    old = {address for address, at in found.items() if now_ms - int(at) >= KEPT_MS}
    for address in old:
        served(store, slug, address, found[address])
    return {address: found[address] for address in sorted(found.keys() - old)}


def served(store: RedisStore, slug: str, address: str, at: str) -> None:
    """Delete the request of a master seat once it was served, unless it was asked again since ``at``."""
    key = store.key(slug, KEY)

    def body(commands: "Commands") -> None:
        if commands.hget(key, address) == at:
            commands.hdel(key, address)

    step(store.redis, body, (key,))


def fresh(store: RedisStore, slugs: Iterable[str], seen: set[tuple[str, str, str]]) -> bool:
    """Whether a request that is not in ``seen`` waits in one of the swarms; ``seen`` then holds those waiting now."""
    client: Any = store.redis
    found = {(slug, *request) for slug in slugs for request in client.hgetall(store.key(slug, KEY)).items()}
    new = bool(found - seen)
    seen.clear()
    seen.update(found)
    return new
