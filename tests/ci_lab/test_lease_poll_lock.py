"""Throwaway: the lease poll again, with Redis transactions in place of Lua, which the key guard refuses in tests, and
on records with the pending order read once a poll and one claim or finish at a time in the scheduler's one process."""

import threading
from typing import Any

import pytest

from scripts.ci_lab import queue as lab
from tests.ci_lab import test_lease_poll_speed as speed
from tests.ci_lab.test_lease_poll_speed import records as records
from tests.ci_lab.test_lease_poll_speed import redis as redis


class WatchQueue(lab.Queue):
    """CLAIM and FINISH as WATCH and MULTI on Redis: more round trips than the Lua they stand in for."""

    def claim(self, job, worker, token, expires_ms, leased_ms, memory_bytes=0) -> bool:
        key, pending, leased = lab._job(job.id), lab._key("pending"), lab._key("leased")
        waiting, running = lab._head(job.head, "pending"), lab._head(job.head, "leased")
        needed = job.requirement.memory_bytes

        def take(pipe: Any) -> bool:
            others = pipe.zrange(leased, 0, -1)
            read = self.client.pipeline(transaction=False)
            for other in others:
                read.hmget(lab._job(other), ["worker", "memory_bytes"])
            used = sum(int(memory or 0) for owner, memory in read.execute() if owner == worker)
            fits = used + needed <= memory_bytes and pipe.zscore(pending, job.id) is not None
            pipe.multi()
            if fits:
                lease = {"memory_bytes": needed, "state": "leased", "worker": worker, "token": token}
                pipe.zrem(pending, job.id)
                pipe.hset(key, mapping={**lease, "leased_ms": leased_ms, "expires_ms": expires_ms})
                pipe.zadd(leased, {job.id: expires_ms})
                pipe.srem(waiting, job.id)
                pipe.sadd(running, job.id)
            return fits

        return self.client.transaction(take, key, value_from_callable=True)

    def finish(self, job, token, outcome, retention_ms=lab.RETENTION_MS) -> bool:
        key, leased = lab._job(job.id), lab._key("leased")
        running, done = lab._head(job.head, "leased"), lab._head(job.head, "done")

        def end(pipe: Any) -> bool:
            holds = pipe.hget(key, "token") == token and pipe.zscore(leased, job.id) is not None
            pipe.multi()
            if holds:
                pipe.zrem(leased, job.id)
                pipe.hset(key, mapping={"state": "done", "outcome": outcome, "token": ""})
                pipe.srem(running, job.id)
                pipe.sadd(done, job.id)
                pipe.pexpire(key, retention_ms)
                pipe.pexpire(done, retention_ms)
            return holds

        return self.client.transaction(end, key, value_from_callable=True)


class TurnQueue(speed.OneReadQueue):
    """One claim or finish at a time: the scheduler is the only process that writes the queue."""

    def __init__(self, client: Any) -> None:
        super().__init__(client)
        self.turn = threading.Lock()

    def claim(self, *args: Any, **kwargs: Any) -> bool:
        with self.turn:
            return super().claim(*args, **kwargs)

    def finish(self, *args: Any, **kwargs: Any) -> bool:
        with self.turn:
            return super().finish(*args, **kwargs)


@pytest.mark.timeout(400)
@pytest.mark.parametrize("size", [3_200, 4_700])
@pytest.mark.parametrize("where", ["redis", "records, one read a poll"])
def test_eight_workers_poll_in_turn(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, size: int, where: str
) -> None:
    if where == "redis":
        monkeypatch.setattr(speed.lab, "Queue", WatchQueue)
    monkeypatch.setattr(speed, "OneReadQueue", TurnQueue)
    speed.test_eight_workers_poll(request, size, where)
