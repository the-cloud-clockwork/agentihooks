"""Implementation of the fenced records port over the store client: per swarm hash tagged hashes written in one step."""

import json
from collections.abc import Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from scripts.inbox.record_step import step
from scripts.tick.ports.records import BLIND, FencedBatch, LeaseFence, Record, RevisionConflict, StaleLease

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

__all__ = ["CONFLICT", "LAYOUT", "LOG_CAP", "META", "RedisRecords", "STALE", "fence_key"]

META = "meta"
LAYOUT = "layout"
LOG_CAP = 1000
STALE = "FENCE_STALE"
CONFLICT = "FENCE_CONFLICT"


def _prefix() -> str:
    from scripts.swarm.store import PREFIX

    return PREFIX


def _decode(raw: str | bytes) -> Record:
    row = json.loads(raw)
    return Record(revision=int(row["r"]), value=row["v"])


def _record(raw: str | bytes | None) -> Record | None:
    return None if raw is None else _decode(raw)


def _encode(value: object) -> str:
    return json.dumps(value, separators=(",", ":"))


def _moved(raw: str | None, wanted: LeaseFence) -> str:
    """Why the stored lease refuses the fence; empty when it admits it."""
    lease = None if raw is None else _decode(raw).value
    if not isinstance(lease, dict):
        return "no controller lease"
    held = cast(dict[str, Any], lease)
    if (
        (wanted.owner and held["owner"] != wanted.owner)
        or held["epoch"] != wanted.epoch
        or held["expires_at"] <= wanted.now_ms
    ):
        return "the controller lease moved"
    return ""


def fence_key(slug: str, part: str, prefix: str | None = None) -> str:
    """The key of one fenced records part."""
    return f"{prefix or _prefix()}:{{{slug}}}:fence:{part}"


class RedisRecords:
    """Every fenced record of a swarm lives under keys sharing the swarm's hash tag."""

    def __init__(self, redis: Any, prefix: str | None = None, touched: str = "") -> None:
        """touched names a hash each batch stamps with its revision, so transactions watching that hash abort."""
        self.redis = redis
        self.prefix = prefix or _prefix()
        self.touched = touched

    def key(self, slug: str, part: str) -> str:
        return fence_key(slug, part, self.prefix)

    def revision_key(self, slug: str) -> str:
        return self.key(slug, "revision")

    def log_key(self, slug: str) -> str:
        return self.key(slug, "log")

    def layout(self, slug: str) -> str:
        found = _record(self.redis.hget(self.key(slug, META), LAYOUT))
        return found.value if found is not None and isinstance(found.value, str) else ""

    def sections(self, slug: str, names: Sequence[str]) -> dict[str, dict[str, Record]]:
        with self.redis.pipeline(transaction=True) as pipe:
            for name in names:
                pipe.hgetall(self.key(slug, name))
            found = pipe.execute()
        return {name: {field: _decode(raw) for field, raw in found[index].items()} for index, name in enumerate(names)}

    def record(self, slug: str, section: str, key: str) -> Record | None:
        return _record(self.redis.hget(self.key(slug, section), key))

    def batch_keys(self, slug: str, batch: FencedBatch) -> list[str]:
        """The keys the fenced batch reads and writes: the revision, the log, the lease, the touched hash and the
        section of every write."""
        touched = self.touched or self.key(slug, "touched")
        keys = [self.revision_key(slug), self.log_key(slug), self.key(slug, META), touched]
        return keys + [self.key(slug, write.section) for write in batch.writes]

    def _commit(self, commands: "Commands", slug: str, batch: FencedBatch, touched: str) -> int:
        """Every check first, whose refusal starts with STALE or CONFLICT, then every write."""
        from scripts.storage.errors import StoreRefused

        if batch.lease is not None and (moved := _moved(commands.hget(self.key(slug, META), "lease"), batch.lease)):
            raise StoreRefused(f"{STALE} {moved}")
        checked: dict[str, list[str]] = {}
        for write in batch.writes:
            if write.expected != BLIND:
                checked.setdefault(write.section, []).append(write.key)
        held = {
            (section, field): 0 if raw is None else _decode(raw).revision
            for section, fields in checked.items()
            for field, raw in zip(fields, commands.hmget(self.key(slug, section), fields))
        }
        for write in batch.writes:
            if write.expected != BLIND and held[write.section, write.key] != write.expected:
                raise StoreRefused(f"{CONFLICT} {write.key}")
        revision: int = commands.incr(self.revision_key(slug))
        for write in batch.writes:
            if write.kind == "put":
                row = f'{{"r":{revision},"v":{_encode(write.value)}}}'
                commands.hset(self.key(slug, write.section), write.key, row)
            elif write.kind == "delete":
                commands.hdel(self.key(slug, write.section), write.key)
        commands.hset(touched, f"{slug}:records", revision)
        owner = batch.lease.owner if batch.lease is not None else ""
        entry = {"revision": revision, "owner": owner, "records": len(batch.writes)}
        commands.xadd(self.log_key(slug), entry, maxlen=LOG_CAP, approximate=False)
        return revision

    def queue_batch(self, client: Any, slug: str, batch: FencedBatch) -> Any:
        """Commits the fenced batch on a client, or queues it on a pipeline, whose execute raises its refusal."""
        keys = self.batch_keys(slug, batch)
        return step(client, partial(self._commit, slug=slug, batch=batch, touched=keys[3]), keys)

    def move(
        self,
        slug: str,
        watched: Sequence[str],
        plan: Callable[[Any], tuple[Callable[[Any], object], FencedBatch] | None],
    ) -> int | None:
        """Plans under a watch on watched and the record revision, then commits the plan's stage and batch at once.

        Returns the batch size, 0 when the plan declines, or None when a watched key changed before the commit.
        """
        from scripts.storage.errors import Changed

        with self.redis.pipeline() as pipe:
            try:
                pipe.watch(*watched, self.revision_key(slug))
                planned = plan(pipe)
                if planned is None:
                    pipe.unwatch()
                    return 0
                stage, batch = planned
                pipe.multi()
                stage(pipe)
                self.queue_batch(pipe, slug, batch)
                pipe.execute()
                return len(batch.writes)
            except Changed:
                return None

    def fenced_batch(self, slug: str, batch: FencedBatch, beside: Callable[[Any], object] | None = None) -> int:
        """Checks the lease fence and every expected revision, then writes every record or none of them. beside stages
        more on the same transaction first."""
        from scripts.storage.errors import StoreRefused

        try:
            if beside is None:
                return int(self.queue_batch(self.redis, slug, batch))
            with self.redis.pipeline() as pipe:
                beside(pipe)
                self.queue_batch(pipe, slug, batch)
                return int(pipe.execute()[-1])
        except StoreRefused as exc:
            text = str(exc)
            if STALE in text:
                raise StaleLease(text) from exc
            if CONFLICT in text:
                raise RevisionConflict(text) from exc
            raise
