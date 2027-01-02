"""The changes of the lab queue, as steps on NATS records.

Each body gets an object with the redis-py command names. It may run more than once, so it changes nothing but the
records."""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from threading import Lock
from typing import TYPE_CHECKING, Any

from scripts.ci_lab.delivery import CLASSES
from scripts.ci_lab.joined_writes import Joined
from scripts.ci_lab.outcomes import UNSERVED, UNSTORED
from scripts.inbox.record_step import step

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

__all__ = [
    "BACKFILL",
    "BAND",
    "FRONT",
    "GATE",
    "LAG",
    "LEAD",
    "PROMOTION",
    "PULL_REQUEST",
    "QUEUE",
    "RANKS",
    "Change",
    "claim",
    "crash",
    "defer",
    "demote",
    "drop",
    "enqueue",
    "extend",
    "finish",
    "place",
    "prune",
    "reap",
    "retire",
    "retry",
    "score",
    "tally",
]

RANKS = len(CLASSES)
BAND = 2**40
LAG = BAND // 2
FRONT = BAND // 4
GATE = 3 * BAND // 8
LEAD = 2**13
PULL_REQUEST = CLASSES.index("pull_request")
QUEUE = CLASSES.index("queue")
PROMOTION = CLASSES.index("promotion")
BACKFILL = CLASSES.index("backfill")


@dataclass(frozen=True)
class Change:
    """One atomic change of the queue. client may be a pipeline, which is executed in turn by whoever opened it. ahead
    names keys the body will read, so records are read together.

    The queue's writes take turns, since two at once refuse each other and the scheduler is the queue's only writer;
    those that wait for the turn together are stored together. The count of a finished job has a turn of its own: it
    changes one record, which no worker writes once the job finished."""

    client: Any
    body: "Callable[[Commands, Sequence[str], Sequence[Any]], int | str]"
    turn: Lock = field(default_factory=Lock)
    joined: Joined = field(default_factory=Joined)

    def __call__(self, keys: Sequence[str], args: Sequence[Any], client: Any = None, ahead: Sequence[str] = ()) -> Any:
        def body(redis: "Commands") -> int | str:
            return self.body(redis, keys, args)

        together = (*keys, *ahead)
        if client is not None:
            return step(client, body, together)
        return self.joined.store(self.turn, self.client, getattr(self.body, "__name__", "write"), body, together)


def score(counter: int, rank: int) -> int:
    return counter - (RANKS - rank) * BAND


def place(rank: int, lag: int) -> tuple[int, bool]:
    """Where the jobs of a class lease, the first lowest: a pull request class job behind every dev push job, unless a
    release gate waits for it."""
    behind = rank == PULL_REQUEST and lag > -GATE
    return (PROMOTION if behind else rank), behind


def _moved(redis: "Commands", source: str, target: str, job: str) -> None:
    if redis.srem(source, job):
        redis.sadd(target, job)


def _ranked(redis: "Commands", key: str, held: dict[str, str], rank: int | None, lag: int) -> None:
    if rank is None or rank == int(held.get("rank", RANKS)):
        return
    redis.hset(key, mapping={"rank": rank, "lag": lag})
    if not lag:
        redis.hdel(key, "lag")


def _again(redis: "Commands", key: str, pending: str, seq: str, job: str, ahead: int = 0) -> None:
    rank, lag = redis.hmget(key, ["rank", "lag"])
    if minimum := redis.hget(key, "minimum_slots"):
        redis.hset(key, "slots", minimum)
    placed = score(redis.incr(seq), RANKS if rank is None else int(rank))
    redis.zadd(pending, {job: placed + int(lag or 0) - ahead})


def _ended(redis: "Commands", key: str, done: str, retention_ms: int) -> None:
    redis.pexpire(key, retention_ms)
    redis.pexpire(done, retention_ms)


def enqueue(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    key, pending, seq, waiting, done = keys
    job, head, rank, lag, *fields = args
    held = redis.hgetall(key)
    if held:
        ended = held.get("outcome")
        if ended not in UNSTORED or (ended == UNSERVED and held.get("retired") == "1"):
            placed, before = redis.zscore(pending, job), int(held.get("rank", RANKS))
            had = int(held.get("lag", 0))
            sooner = place(rank, lag) < place(before, had) or (rank == before and lag < min(had, 0))
            if placed is not None and sooner:
                redis.hset(key, "rank", rank)
                counter = int(placed) - had
                redis.zadd(pending, {job: score(counter, rank) - score(0, before) + lag})
                if lag:
                    redis.hset(key, "lag", lag)
                else:
                    redis.hdel(key, "lag")
            return 0
        redis.delete(key)
        redis.srem(done, job)
    redis.hset(key, mapping={"head": head, **dict(zip(fields[::2], fields[1::2]))})
    redis.zadd(pending, {job: score(redis.incr(seq), rank) + lag})
    redis.sadd(waiting, job)
    return 1


def drop(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    key, pending, waiting = keys
    if not redis.zrem(pending, args[0]):
        return 0
    redis.delete(key)
    redis.srem(waiting, args[0])
    return 1


def retire(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    key = keys[0]
    if not redis.exists(key):
        return 0
    redis.hset(key, "retired", "1")
    return drop(redis, keys, args) if redis.hget(key, "state") == "pending" else 0


def claim(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    key, pending, leased, waiting, running = keys
    job, worker, token, expires_ms, leased_ms, allowed, needed, jobs, most, slots = args
    used = 0
    for other in redis.zrange(leased, 0, -1):
        owner, memory = redis.hmget(f"{jobs}{other}", ["worker", "memory_bytes"])
        used += int(memory or most) if owner == worker else 0
    if used + needed > allowed or not redis.zrem(pending, job):
        return 0
    lease = {
        "memory_bytes": needed,
        "state": "leased",
        "worker": worker,
        "token": token,
        "minimum_slots": int(redis.hget(key, "slots") or 1),
        "slots": slots,
    }
    redis.hset(key, mapping={**lease, "leased_ms": leased_ms, "heartbeat_ms": 0, "expires_ms": expires_ms})
    redis.zadd(leased, {job: expires_ms})
    _moved(redis, waiting, running, job)
    return 1


def tally(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    return redis.hsetnx(keys[0], f"tallied:{args[0]}", 1) if redis.exists(keys[0]) else 0


def extend(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    key, leased = keys
    job, token, expires_ms, heartbeat_ms = args
    if not token or redis.hget(key, "token") != token or redis.zscore(leased, job) is None:
        return 0
    redis.zadd(leased, {job: expires_ms})
    redis.hset(key, mapping={"heartbeat_ms": heartbeat_ms, "expires_ms": expires_ms})
    return 1


def crash(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    key, leased = keys
    job, token, reason = args
    if not token or redis.hget(key, "token") != token or redis.zscore(leased, job) is None:
        return 0
    redis.hset(key, "crash", reason)
    return 1


def finish(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    key, leased, running, done = keys
    job, token, outcome, retention_ms = args
    if not token or redis.hget(key, "token") != token or not redis.zrem(leased, job):
        return 0
    redis.hset(key, mapping={"state": "done", "outcome": outcome, "token": ""})
    _moved(redis, running, done, job)
    _ended(redis, key, done, retention_ms)
    return 1


def reap(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> str:
    key, leased, pending, seq, running, waiting, done = keys
    job, now_ms, requeues, lost, retention_ms, full, rank, lag = args
    expires = redis.zscore(leased, job)
    if expires is None or expires > now_ms:
        return ""
    held = redis.hgetall(key)
    history = json.loads(held.get("lease_history", "[]"))
    times = {name: int(held.get(name, 0)) for name in ("leased_ms", "heartbeat_ms")}
    crashed = {"crash": held["crash"]} if "crash" in held else {}
    ended = {"expires_ms": int(expires), "reaped_ms": now_ms, "worker": held.get("worker", "")}
    history.append({**times, **ended, **crashed})
    redis.hset(key, mapping={"lease_history": json.dumps(history), "expires_ms": int(expires)})
    if crashed:
        redis.hdel(key, "crash")
    redis.zrem(leased, job)
    if int(held.get("attempts", 0)) < requeues and held.get("retired") != "1":
        redis.hincrby(key, "attempts", 1)
        charge = {} if crashed else {"memory_bytes": max(int(held.get("memory_bytes", 0)), full)}
        redis.hset(key, mapping={"state": "pending", "worker": "", "token": "", **charge})
        _ranked(redis, key, held, rank, lag)
        _again(redis, key, pending, seq, job, ahead=FRONT)
        _moved(redis, running, waiting, job)
        redis.persist(key)
        return "pending"
    redis.hset(key, mapping={"state": "lost", "outcome": lost, "token": ""})
    _moved(redis, running, done, job)
    _ended(redis, key, done, retention_ms)
    return "lost"


def retry(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    key, pending, seq, done, waiting = keys
    job, rank, lag = args
    held = redis.hgetall(key)
    if held.get("state") != "done" or held.get("retired") == "1":
        return 0
    history = json.loads(held.get("lease_history", "[]"))
    times = {name: int(held.get(name, 0)) for name in ("leased_ms", "heartbeat_ms", "expires_ms")}
    history.append({**times, "outcome": held.get("outcome", ""), "worker": held.get("worker", "")})
    redis.hset(key, "lease_history", json.dumps(history))
    redis.hincrby(key, "attempts", 1)
    redis.hset(key, mapping={"state": "pending", "worker": "", "outcome": ""})
    _ranked(redis, key, held, rank, lag)
    _again(redis, key, pending, seq, job)
    _moved(redis, done, waiting, job)
    redis.persist(key)
    return 1


def demote(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    key, pending = keys
    job, within = args
    rank, lag = redis.hmget(key, ["rank", "lag"])
    if rank is None or int(rank) != within or lag is not None:
        return 0
    redis.hset(key, "lag", LAG)
    if (placed := redis.zscore(pending, job)) is not None:
        redis.zadd(pending, {job: placed + LAG})
    return 1


def defer(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    key, pending = keys
    job, later = args
    rank, lag = redis.hmget(key, ["rank", "lag"])
    if rank is None or int(rank) >= QUEUE:
        return 0
    redis.hset(key, "rank", later)
    redis.hdel(key, "lag")
    if (placed := redis.zscore(pending, job)) is not None:
        counter = int(placed) - int(lag or 0) - score(0, int(rank))
        redis.zadd(pending, {job: score(counter, later)})
    return 1


def prune(redis: "Commands", keys: Sequence[str], args: Sequence[Any]) -> int:
    offers = redis.hgetall(keys[0])
    old = [worker for worker, offer in offers.items() if int(offer.split()[-1]) < args[0]]
    return redis.hdel(keys[0], *old) if old else 0
