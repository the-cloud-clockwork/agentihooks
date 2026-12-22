"""Throwaway: eight workers poll a pending set of production size on Redis and on NATS records, while jobs finish."""

import json
import statistics
import subprocess
import threading
import time
import warnings
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import queue as lab
from scripts.ci_lab.leases import Leases
from scripts.ci_lab.requirements import GIB
from tests.events import nats_server

HEAD = "a" * 40
WORKERS = 8
LEASED = 40
SECONDS = 15
RUNS = [(size, where) for size in (3_200, 4_700) for where in ("redis", "records", "records, one read a poll")]


class StepQueue(lab.Queue):
    """CLAIM and FINISH as steps, from the drafts."""

    def claim(self, job, worker, token, expires_ms, leased_ms, memory_bytes=0) -> bool:
        from scripts.inbox.record_client import Script, step

        key, pending, leased = lab._job(job.id), lab._key("pending"), lab._key("leased")
        waiting, running = lab._head(job.head, "pending"), lab._head(job.head, "leased")
        needed = job.requirement.memory_bytes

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

        return bool(step(self.client, body, Script("", (key, pending, leased, waiting, running))))

    def finish(self, job, token, outcome, retention_ms=lab.RETENTION_MS) -> bool:
        from scripts.inbox.record_client import Script, step

        key, leased = lab._job(job.id), lab._key("leased")
        running, done = lab._head(job.head, "leased"), lab._head(job.head, "done")

        def body(redis: Any) -> int:
            if not token or redis.hget(key, "token") != token or not redis.zrem(leased, job.id):
                return 0
            redis.hset(key, mapping={"state": "done", "outcome": outcome, "token": ""})
            if redis.srem(running, job.id):
                redis.sadd(done, job.id)
            redis.pexpire(key, retention_ms)
            redis.pexpire(done, retention_ms)
            return 1

        return bool(step(self.client, body, Script("", (key, leased, running, done))))


class OneReadQueue(StepQueue):
    """The pending order read once a poll, and the jobs in pages of 64."""

    def ordered(self, page: int = lab.PAGE) -> Iterator[str]:
        held = self.__dict__.setdefault("held", threading.local())
        names = self.pending()
        for start in range(0, len(names), page):
            some = names[start : start + page]
            held.jobs = dict(zip(some, self.jobs(some)))
            yield from some

    def job(self, job: str) -> Any:
        jobs = getattr(self.__dict__.setdefault("held", threading.local()), "jobs", {})
        return jobs[job] if job in jobs else super().job(job)


@pytest.fixture
def redis(tmp_path: Path) -> Iterator[Any]:
    import redis as redis_py

    port = nats_server.free_port()
    process = subprocess.Popen(
        ["redis-server", "--port", str(port), "--bind", "127.0.0.1", "--dir", str(tmp_path), "--save", ""],
        stdout=subprocess.DEVNULL,
    )
    client = redis_py.Redis(port=port, decode_responses=True)
    for _ in range(200):
        try:
            client.ping()
            break
        except redis_py.ConnectionError:
            time.sleep(0.05)
    yield client
    process.terminate()
    process.wait(20)


@pytest.fixture
def records(tmp_path: Path) -> Iterator[Any]:
    from scripts.events import nats
    from scripts.events.config import BusConfig
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(backend="nats", url=url))
        opened = Answering(bus, "lab")
        opened.provision()
        opened.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        yield StoreClient(None, lambda: opened)
        bus.close()


def _fill(client: Any, size: int) -> list[str]:
    """size pending jobs and LEASED leased ones, written the same way on both stores."""
    names = [f"{HEAD}:test:{number:064x}" for number in range(size + LEASED)]
    record = {
        "head": HEAD, "base": "b" * 40, "grader": "c" * 40, "kind": "test", "manifest_digest": "d" * 64, "slots": 1,
        "memory_bytes": GIB, "capabilities": "[]", "attempts": 0, "worker": "", "outcome": "", "rank": 3,
        "graded_commit": "", "members": json.dumps([f"tests/a/test_{part}.py::test_{'x' * 60}" for part in range(12)]),
    }  # fmt: skip
    for start in range(0, len(names), 200):
        pipe = client.pipeline(transaction=False)
        for number, name in enumerate(names[start : start + 200], start):
            state = {"state": "leased", "token": f"t{number}"} if number >= size else {"state": "pending"}
            pipe.hset(lab._job(name), mapping={**record, "key": name.rpartition(":")[2], **state})
        pipe.execute()
    now = int(time.time() * 1000)
    for start in range(0, size, 400):
        some = names[:size][start : start + 400]
        client.zadd(lab._key("pending"), {name: start + place for place, name in enumerate(some)})
        client.sadd(lab._head(HEAD, "pending"), *some)
    client.zadd(lab._key("leased"), {name: now + 3_600_000 for name in names[size:]})
    client.sadd(lab._head(HEAD, "leased"), *names[size:])
    return names[size:]


def _spread(values: list[float]) -> str:
    if not values:
        return "none"
    ordered = sorted(values)
    late = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
    return f"n {len(ordered)}, median {statistics.median(ordered) * 1000:.0f}, 95% {late * 1000:.0f}, max {ordered[-1] * 1000:.0f} ms"


@pytest.mark.timeout(400)
@pytest.mark.parametrize(("size", "where"), RUNS)
def test_eight_workers_poll(request: pytest.FixtureRequest, size: int, where: str) -> None:
    client = request.getfixturevalue("redis" if where == "redis" else "records")
    kind = {"redis": lab.Queue, "records": StepQueue}.get(where, OneReadQueue)
    began = time.monotonic()
    finishing = _fill(client, size)
    said = [f"{where}, {size} pending: filled in {time.monotonic() - began:.1f} s"]
    for scenario, memory in (("no job fits, whole set read", 0), ("one job granted a poll", GIB)):
        queue = kind(client)
        leases = Leases(queue, 3_600_000, lambda: int(time.time() * 1000), lambda ms: time.sleep(ms / 1000), 500)
        polls, finishes, passes, failed = [], [], [], []
        done = threading.Event()

        def timed(into: list[float], call: Any, failed: list[str] = failed) -> Any:
            start = time.monotonic()
            try:
                answer = call()
            except Exception as error:
                failed.append(f"{type(error).__name__}: {error}"[:100])
                return None
            into.append(time.monotonic() - start)
            return answer

        def worker(name: str, memory: int = memory, leases: Leases = leases, polls: Any = polls, done: Any = done):
            take = partial(leases._take, name, 1, frozenset(), memory, 2**60)
            while not done.is_set():
                timed(polls, take)
                done.wait(0.5)

        def finisher(queue: Any = queue, finishes: Any = finishes, done: Any = done) -> None:
            number = 0
            while not done.is_set():
                name = finishing[number % LEASED]
                token, number = f"t{int(name[-64:], 16)}", number + 1
                timed(finishes, partial(queue.finish, queue.job(name), token, "passed"))
                client.hset(lab._job(name), mapping={"state": "leased", "token": token, "outcome": ""})
                client.zadd(lab._key("leased"), {name: int(time.time() * 1000) + 3_600_000})
                client.sadd(lab._head(HEAD, "leased"), name)
                done.wait(0.2)

        def ticking(queue: Any = queue, passes: Any = passes, done: Any = done) -> None:
            while not done.is_set():
                timed(passes, lambda: queue.slots(queue.pending()))
                done.wait(2)

        threads = [threading.Thread(target=worker, args=(f"w{number}",)) for number in range(WORKERS)]
        threads += [threading.Thread(target=finisher), threading.Thread(target=ticking)]
        cpu, start = time.process_time(), time.monotonic()
        for thread in threads:
            thread.start()
        time.sleep(SECONDS)
        done.set()
        for thread in threads:
            thread.join(120)
        took = time.monotonic() - start
        said.append(
            f"{scenario}: poll {_spread(polls)}; finish {_spread(finishes)}; pass {_spread(passes)};"
            f" cpu {(time.process_time() - cpu) / took * 100:.0f}% of one core over {took:.0f} s;"
            f" failed {len(failed)} {sorted(set(failed))[:2]}; pending after {client.zcard(lab._key('pending'))}"
        )
    warnings.warn("LEASE POLL | " + " | ".join(said), stacklevel=1)
