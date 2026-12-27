from __future__ import annotations

import subprocess
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from scripts.doctor.priming import doctor_slug
from scripts.swarm import naming
from scripts.swarm.store import PREFIX, RedisStore

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient


def repository(repo: str, run: Callable = subprocess.run) -> str:
    try:
        result = run(
            ["git", "-C", repo, "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError:
        return str(Path(repo).resolve())
    return str(Path(result.stdout.strip()).resolve()) if result.returncode == 0 else str(Path(repo).resolve())


def key(repo: str) -> str:
    identity = sha256(repository(repo).encode()).hexdigest()
    return f"{PREFIX}:promotion-owner:{identity}"


def owner(repo: str, store: RedisStore, states: Collection[str] = ("running",)) -> str:
    """The swarm in one of the states that works on the repository: the recorded one first, then the first that is
    no Doctor swarm; empty without one. Writes nothing."""
    candidates = {
        name
        for name in store.slugs()
        if not naming.PROOF_RE.fullmatch(name)
        and (config := store.config(name)).state in states
        and repository(config.repo) == repository(repo)
    }
    recorded = store.redis.hget(key(repo), "owner")
    if recorded in candidates:
        return recorded
    preferred = [name for name in candidates if not (peer := store.peer(name)) or doctor_slug(peer) != name]
    return min(preferred or candidates, default="")


def select(slug: str, repo: str, store: RedisStore) -> str:
    record = key(repo)
    previous = store.redis.hget(record, "owner")
    running = owner(repo, store)
    if running and running == previous:
        return running
    chosen = running or slug
    store.redis.hset(record, mapping={"owner": chosen, "previous": previous or "", f"swarm:{chosen}": chosen})
    return chosen


def history(repo: str, redis: StoreClient) -> set[str]:
    return {value for field, value in redis.hgetall(key(repo)).items() if field.startswith("swarm:")}


@contextmanager
def intake(slug: str, repo: str, store: RedisStore) -> Iterator[str | None]:
    lock, token = f"{key(repo)}:lock", uuid4().hex
    if not store.redis.set(lock, token, nx=True, ex=300):
        yield None
        return
    try:
        yield select(slug, repo, store)
    finally:
        if store.redis.get(lock) == token:
            store.redis.delete(lock)
