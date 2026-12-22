"""Time whole tick passes on a real Redis and, after the real move, on three real NATS servers, with made up data."""

import asyncio
import collections
import functools
import json
import os
import sys
import threading
import time
from contextlib import ExitStack
from unittest.mock import Mock, patch

REDIS, NATS, SIZES = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
SLUG, PASSES = "sw", 8


class Waits:
    """Seconds and calls spent in the store, the outermost call of each thread only."""

    def __init__(self):
        self.lock, self.local = threading.Lock(), threading.local()
        self.reset()

    def reset(self):
        self.requests = 0
        self.seconds, self.calls, self.slow, self.costs = 0.0, collections.Counter(), [], collections.Counter()

    def wrap(self, owner, name, label):
        real = getattr(owner, name)

        @functools.wraps(real)
        def timed(*args, **kwargs):
            if getattr(self.local, "inside", False):
                return real(*args, **kwargs)
            self.local.inside, begun = True, time.perf_counter()
            try:
                return real(*args, **kwargs)
            finally:
                self.local.inside, took = False, time.perf_counter() - begun
                with self.lock:
                    shown = label(args)
                    self.seconds += took
                    self.calls[shown] += 1
                    self.costs[shown] += took
                    self.slow.append((round(took * 1000, 1), shown))

        setattr(owner, name, timed)


WAITS = Waits()


def named(calls):
    names = [call[0] if isinstance(call[0], str) else str(call[0][0]) for call in calls]
    return "+".join(dict.fromkeys(names)).lower()[:60]


def watch_the_stores():
    import redis

    from scripts.inbox.record_client import StoreClient
    from scripts.inbox.record_store import RecordStore

    WAITS.wrap(redis.Redis, "execute_command", lambda args: str(args[1]).lower())
    WAITS.wrap(redis.client.Pipeline, "immediate_execute_command", lambda args: str(args[1]).lower())
    WAITS.wrap(redis.client.Pipeline, "execute", lambda args: "pipeline")
    for name in ("read", "transact"):
        WAITS.wrap(RecordStore, name, lambda args, name=name: f"{name} {named(args[1])}")
    for name in ("scan", "watch"):
        WAITS.wrap(RecordStore, name, lambda args, name=name: name)
    WAITS.wrap(StoreClient, "_gate", lambda args: "gate")
    from nats.aio.client import Client

    request = Client.request

    async def counted(self, *args, **kwargs):
        WAITS.requests += 1
        return await request(self, *args, **kwargs)

    Client.request = counted


def say(kind, **row):
    print("REPLAY", json.dumps({"kind": kind, **row}), flush=True)


def seed(store):
    from scripts.handoff import transfers
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fencing
    from scripts.swarm.store import AgentRecord, SwarmConfig

    begun = time.monotonic()
    store.create(SwarmConfig(SLUG, ".", 2, 0, state="running"))
    agents = []
    for number in (1, 2):
        agent = AgentRecord(
            store.next_name(SLUG, "eng"), "eng", f"t{number}", seat=f"eng-{number}@{SLUG}", state="working"
        )
        agents.append(store.start_execution(SLUG, agent))
        store.seats.occupy(agent.seat, agent.name, 1)
        store.claim(SLUG, agent.task, agent.name, 86_400_000)
    fencing.migrate_records(store, SLUG, writers_upgraded=True)
    fence = next(key for key in store.redis.scan_iter(match="*:fence:executions"))
    execution, row = next(iter(store.redis.hgetall(fence).items()))
    archive = fence.replace(":executions", ":archive")
    pipe = store.redis.pipeline(transaction=False)
    for number in range(SIZES["archive"]):
        pipe.hset(archive, f"{number:032x}", row.replace(execution, f"{number:032x}"))
        if number % 2000 == 1999:
            pipe.execute()
    pointer = store.seats.key("").rstrip(":")
    for number in range(SIZES["seated"]):
        name = f"{SLUG}-eng-x{number}"
        pipe.set(f"{pointer}-of:{name}", f"eng-{number % 40 + 1}@{SLUG}")
        pipe.set(f"{pointer}-of:{name}:exit", json.dumps({"at": number, "state": "finished"}))
        if number % 2000 == 1999:
            pipe.execute()
    pipe.execute()
    for number in range(SIZES["transfers"]):
        given = AgentRecord(f"{SLUG}-eng-x{number}", "eng", f"t{number % 900}", seat=f"eng-{number % 40 + 1}@{SLUG}")
        transfers.record(store, SLUG, given, "recycle", "# Next\n- go on\n" + "x" * 3500, number + 1)
    inbox = InboxStore(store.redis)
    for number in range(SIZES["items"]):
        address = f"eng-{number % 40 + 1}@{SLUG}"
        item = inbox.send("operator-desk", address, f"note {number} " + "y" * 400)
        if number % 40:
            inbox.close(item.id, address, "done", "seen")
    say(
        "seeded", seconds=round(time.monotonic() - begun, 1), keys=store.redis.dbsize(), agents=[a.name for a in agents]
    )
    return agents


def passes(side, store, agents):
    from scripts.swarm import cli
    from tests.inbox.test_wake import FakeHerdr
    from tests.swarm.test_tick import FakeLedger, FakeRuntime

    tasks = [{"id": a.task, "state": "claimed", "claimed_by": a.name, "title": a.task} for a in agents]
    tasks += [{"id": f"t{number}", "state": "done", "done": True} for number in range(3, SIZES["tasks"] // 2)]
    tasks += [
        {"id": f"t{number}", "state": "open", "depends_on": ["t1"]}
        for number in range(SIZES["tasks"] // 2, SIZES["tasks"])
    ]
    ledger, runtime = FakeLedger(tasks), FakeRuntime()
    runtime.live = {a.name for a in agents}
    for number in range(PASSES):
        WAITS.reset()
        begun, cpu = time.perf_counter(), time.process_time()
        actions = cli.run_tick(store, SLUG, ledger, runtime, FakeHerdr({}), scheduled=True)
        wall, cpu = time.perf_counter() - begun, time.process_time() - cpu
        say(
            "pass",
            side=side,
            number=number,
            wall_s=round(wall, 2),
            cpu_s=round(cpu, 2),
            store_s=round(WAITS.seconds, 3),
            waits=sum(WAITS.calls.values()),
            requests=WAITS.requests,
            calls=WAITS.calls.most_common(25),
            slowest=sorted(WAITS.slow, reverse=True)[:8],
            costs=[(kind, round(took, 3), WAITS.calls[kind]) for kind, took in WAITS.costs.most_common(8)],
            actions=[str(a)[:160] for a in actions][:12],
        )
    [(_, last)] = store.redis.xrevrange(store.key(SLUG, "tick:passes"), count=1) or [("", {})]
    say("last pass record", side=side, record=str(last)[:3000])


def offline(stack):
    from hooks.classifier import ClassifierUnavailable
    from scripts.hive import write_stop
    from scripts.swarm import difficulty, github_reads

    stack.enter_context(patch.object(write_stop, "unknown", lambda redis: []))
    for name in ("rest", "snapshot", "conditional_pages", "job_log", "run"):
        stack.enter_context(patch.object(github_reads, name, side_effect=FileNotFoundError("GitHub is offline")))
    stack.enter_context(patch.object(difficulty, "decide", Mock(side_effect=ClassifierUnavailable("offline"))))


def count_drops():
    """The messages the client drops because too much waits on one subscription."""
    from nats import errors

    drops, real = [], errors.SlowConsumerError.__init__

    def counted(self, *args, **kwargs):
        drops.append(time.monotonic())
        real(self, *args, **kwargs)

    errors.SlowConsumerError.__init__ = counted
    return drops


def evidence(bus, plain, records, drops):
    """What the client saw, and how many messages of the largest hash one consumer gets when it is read again."""
    from scripts.events import nats_batch
    from scripts.inbox.records import key_of

    key = next(iter(plain.scan_iter(match="*:fence:archive")))
    say(
        "move failed",
        archive_bytes=plain.memory_usage(key, samples=0),
        rows=plain.hlen(key),
        stats=dict(bus._nc.stats),
        connected=bus._nc.is_connected,
        drops=len(drops),
    )
    subject = f"$KV.replay.p.{key_of(*key.split(':'))}.>"

    async def reread():
        dropped = len(drops)
        sub, info = await nats_batch._consumer(bus._js, "KV_replay", [subject], False, False)
        begun, sizes, longest = time.monotonic(), [], 0.0
        try:
            while True:
                at = time.monotonic()
                msg = await sub.next_msg(timeout=20)
                longest = max(longest, time.monotonic() - at)
                sizes.append(len(msg.data))
        except Exception as error:
            say(
                "read again",
                subject=subject,
                promised=info["num_pending"] + info["delivered"]["consumer_seq"],
                got=len(sizes),
                bytes=sum(sizes),
                largest=max(sizes, default=0),
                longest_wait_s=round(longest, 2),
                seconds=round(time.monotonic() - begun - 20, 1),
                drops=len(drops) - dropped,
                ended=repr(error)[:200],
                stats=dict(bus._nc.stats),
            )

    asyncio.run_coroutine_threadsafe(reread(), bus._loop._loop).result(120)


def main():
    import redis

    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox import records_move
    from scripts.inbox.record_client import ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering
    from scripts.swarm.store import RedisStore

    plain = redis.Redis.from_url(REDIS, decode_responses=True)
    agents = seed(RedisStore(plain))
    watch_the_stores()
    with ExitStack() as stack:
        offline(stack)
        passes("redis", RedisStore(plain), agents)
        drops = count_drops()
        bus = open_bus(BusConfig(backend="nats", url=NATS))
        records = Answering(bus, "replay")
        records.provision(3)
        begun = time.monotonic()
        try:
            moved = records_move.move(plain, records, ON_RECORDS, settle_s=1)
        except Exception:
            evidence(bus, plain, records, drops)
            raise
        say("moved", seconds=round(time.monotonic() - begun, 1), **moved)
        client = StoreClient(plain, lambda: records)
        assert client.on_records()
        passes("records", RedisStore(client), agents)
        say("done", keys_in_redis=plain.dbsize())
        bus.close()


if __name__ == "__main__":
    print("home", os.environ["HOME"], flush=True)
    main()
