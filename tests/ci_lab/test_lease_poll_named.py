"""Throwaway: what makes a granted poll slow on records. A claim that names every leased job reads them together."""

import threading
import time
import warnings
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.ci_lab import queue as lab
from scripts.events.bus import StateConflict
from scripts.inbox.record_client import Script, step
from scripts.inbox.records import Records
from tests.ci_lab import test_lease_poll_speed as speed
from tests.ci_lab.test_lease_poll_speed import records as records

TURN = threading.RLock()
CHANGES = ("hset", "zadd", "sadd")


class NamedQueue(speed.OneReadQueue):
    """The leased jobs are named, so the step reads them in one answer."""

    named, turn, skip = True, False, False
    claims: list[tuple[float, bool]] = []
    taken: set[str] = set()

    def ordered(self, page: int = lab.PAGE) -> Any:
        for job in super().ordered(page):
            if not (self.skip and job in self.taken):
                yield job

    def _claim_now(self, job, worker, token, expires_ms, leased_ms, memory_bytes) -> bool:
        key, pending, leased = lab._job(job.id), lab._key("pending"), lab._key("leased")
        waiting, running = lab._head(job.head, "pending"), lab._head(job.head, "leased")
        needed = job.requirement.memory_bytes
        others = [lab._job(other) for other in self.leased()] if self.named else []

        def body(redis: Any) -> int:
            used = 0
            for other in redis.zrange(leased, 0, -1):
                owner, memory = redis.hmget(lab._job(other), ["worker", "memory_bytes"])
                used += int(memory or 0) if owner == worker else 0
            if used + needed > memory_bytes or not redis.zrem(pending, job.id):
                return 0
            lease = {"memory_bytes": needed, "state": "leased", "worker": worker, "token": token}
            redis.hset(key, mapping={**lease, "leased_ms": leased_ms, "heartbeat_ms": 0, "expires_ms": expires_ms})
            redis.zadd(leased, {job.id: expires_ms})
            if redis.srem(waiting, job.id):
                redis.sadd(running, job.id)
            return 1

        return bool(step(self.client, body, Script("", (key, pending, leased, waiting, running, *others))))

    def claim(self, job, worker, token, expires_ms, leased_ms, memory_bytes=0) -> bool:
        if self.skip and job.id in self.taken:
            return False
        if self.turn:
            TURN.acquire()
        try:
            if self.skip and job.id in self.taken:
                return False
            start = time.monotonic()
            won = self._claim_now(job, worker, token, expires_ms, leased_ms, memory_bytes)
            self.claims.append((time.monotonic() - start, won))
            if won:
                self.taken.add(job.id)
            return won
        finally:
            if self.turn:
                TURN.release()

    def finish(self, *args: Any, **kwargs: Any) -> bool:
        if not self.turn:
            return super().finish(*args, **kwargs)
        with TURN:
            return super().finish(*args, **kwargs)


class Turning:
    """The client whose single writes wait for their turn too, as a heartbeat in the scheduler would."""

    def __init__(self, client: Any) -> None:
        self.client = client

    def __getattr__(self, name: str) -> Any:
        found = getattr(self.client, name)
        if name not in CHANGES:
            return found

        def command(*args: Any, **kwargs: Any) -> Any:
            with TURN:
                return found(*args, **kwargs)

        return command


VARIANTS = {
    "one by one, claims in turn, other writes not": (False, True, False, False),
    "together, no turn": (True, False, False, False),
    "together, every write in turn": (True, True, False, True),
    "together, every write in turn, taken jobs skipped": (True, True, True, True),
}
RUNS = [(3_200, name) for name in VARIANTS] + [(4_700, name) for name in [*VARIANTS][1:]]


@pytest.mark.timeout(400)
@pytest.mark.parametrize(("size", "name"), RUNS)
def test_what_a_claim_costs(records: Any, monkeypatch: pytest.MonkeyPatch, size: int, name: str) -> None:
    named, turn, skip, all_writes = VARIANTS[name]
    claims, conflicts = list[tuple[float, bool]](), list[int]()
    settings = {"named": named, "turn": turn, "skip": skip, "claims": claims, "taken": set[str]()}
    kind = type("Measured", (NamedQueue,), settings)
    commit = Records.commit

    def counted(self: Records, step: Any) -> None:
        try:
            commit(self, step)
        except StateConflict:
            conflicts.append(1)
            raise

    monkeypatch.setattr(Records, "commit", counted)
    monkeypatch.setattr(speed, "OneReadQueue", kind)
    client = Turning(records) if all_writes else records
    speed.test_eight_workers_poll(SimpleNamespace(getfixturevalue=lambda _: client), size, name)
    won, lost = [took for took, yes in claims if yes], [took for took, yes in claims if not yes]
    warnings.warn(
        f"CLAIM COST | {name}, {size} pending: won {speed._spread(won)}; lost {speed._spread(lost)};"
        f" commits refused {len(conflicts)}",
        stacklevel=1,
    )
