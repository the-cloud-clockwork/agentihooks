"""How long each named step of a work ledger snapshot takes on stand in data of the live swarm's size.

No shard collects this file. A focused proof names one part of it, each part on a runner of its own:

    gh workflow run proofs.yml --ref BRANCH -f proof=tests \
      -f tests='tests/drills/work_ledger_size_probe.py::test_the_steps_of_a_snapshot[state]'

The message counts were read from the live servers on 28 December 2026. ASSUMED ones were not, nor were the sizes of
the values; the events that are not of an execution are smaller than the live ones.

A server beside the reader answers at once, the live one does not: 16 requests at a time took 1.69 ms a key there, so
each request waits ANSWER_S. A snapshot is cut after CUT_S, the five minutes it has to end in.
"""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from itertools import batched
from pathlib import Path
from statistics import median
from typing import Any, TextIO

import nats
import pytest
from nats.js.api import ConsumerConfig

from scripts.events.config import SCOPED_STATE_BUCKETS, BusConfig
from scripts.events.envelope import Envelope
from scripts.events.nats import NatsBus, open_bus
from scripts.events.record_names import BUCKET, LOGIN_BUCKET
from scripts.events.subjects import stream_name, subject
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering
from scripts.inbox.store import PREFIX as INBOX
from scripts.swarm.keyspace import ENV as KEY_ROOT
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import PREFIX
from scripts.tick.adapters.records_redis import META, fence_key
from tests.events.nats_server import cluster, running

SWARM = "rig-grade-swarm"
STATE = {
    "inbox": (522_750, 285_618),
    "spoke-work": (343_539, 51_800),
    "execution-starts": (53_694, 43_600),
    "hive-executions": (23_014, 23_014),
    "spoke-pending": (2_746, 2_746),
    "hive-presence": (1_344, 21),
}
EVENTS, EXECUTION_EVENTS, DEAD = 1_580_298, 23_029, 31_346
RECORDS, ITEMS, HIVES = 1_411_877, 48_720, 21
ASSUMED_TASKS, ASSUMED_CLAIMS, ASSUMED_LIVE, ASSUMED_ARCHIVED = 4_000, 3_000, 200, 20_000
PARTS = {
    "state": {"state"},
    "events": {"events"},
    "store": {"store"},
    "registry": {"registry"},
    "whole": {"state", "events", "store", "registry"},
}
AT_ONCE = 2_000
CUT_S = 300
ANSWER_S = 0.027
QUIET_S = 10
TEXT = "x" * 400
RUN = """
import asyncio, json, os, sys
from contextlib import contextmanager
from pathlib import Path
from nats.aio.client import Client
from scripts.drills import work_ledger, work_sources

sent, made, publish, timed = [0], [0], Client.publish, work_sources.timed
answer_s = float(os.environ["PROBE_ANSWER_S"])

async def counted(self, subject, payload=b"", reply="", headers=None):
    sent[0] += 1
    made[0] += ".CONSUMER.CREATE." in subject
    if reply:
        await asyncio.sleep(answer_s)
    return await publish(self, subject, payload, reply, headers)

@contextmanager
def with_requests(step):
    before, had = sent[0], made[0]
    try:
        with timed(step):
            yield
    finally:
        print(f"{step}: {sent[0] - before} requests", file=sys.stderr, flush=True)
        print(f"{step}: {made[0] - had} consumers", file=sys.stderr, flush=True)

async def singly(js, stream, names):
    found = zip(names, await work_sources.nats_batch.one_by_one(js, stream, names), strict=True)
    return {name: last for name, last in found if last is not None}

Client.publish, work_sources.timed = counted, with_requests
if "PROBE_SINGLY" in os.environ:
    work_sources.readable = singly
tasks = json.loads(Path(sys.argv[1]).read_text())
work_ledger.ledger.resource = lambda *_, **__: tasks
sys.exit(work_ledger.main(sys.argv[2:]))
"""

Message = tuple[str, bytes]


def envelope(kind: str, entity: str, key: str, number: int, **data: Any) -> Envelope:
    return Envelope(f"{number:032x}", kind, SWARM, entity, key, 1, 100, "hive-1", data)


def execution(kind: str, number: int) -> Envelope:
    fields = {
        "task": f"t{number}",
        "task_generation": 1,
        "hive": f"hive-{number % HIVES}",
        "name": f"engineer-{number}",
    }
    return envelope(kind, "execution", f"{number:064x}", number, generation=1, **fields)


def state_value(bucket: str, number: int) -> bytes:
    if bucket == "hive-executions":
        return b"sent"
    if bucket == "hive-presence":
        return json.dumps({"hive": f"hive-{number}", "generation": 1, "expires_ms": 1}).encode()
    if bucket == "inbox":
        return envelope("inbox.sent", "inbox", f"eng-{number % 40}@{SWARM}", number, text=TEXT).encode()
    if bucket == "execution-starts":
        return execution("execution.started", number).encode()
    held = {"state": "started", "claim_revision": 1, "attempt": 1, "event": execution("execution.started", number)}
    return json.dumps({**held, "event": held["event"].to_dict()}).encode()


def state_messages(bucket: str) -> Iterator[Message]:
    messages, keys = STATE[bucket]
    root = subject(SWARM, "state", bucket)
    for number in range(messages):
        key = number % keys
        name = f"hive-{key}" if bucket == "hive-presence" else f"{key:064x}"
        yield f"{root}.{name}", state_value(bucket, key)


def event_messages() -> Iterator[Message]:
    every = EVENTS // EXECUTION_EVENTS
    other, small = subject(SWARM, "events", "inbox", "sent"), b"{}" + b" " * 98
    for number in range(EVENTS):
        turn, rest = divmod(number, every)
        if rest or turn >= EXECUTION_EVENTS:
            yield other, small
        else:
            kind = ("started", "exited")[turn % 2]
            message = execution(f"execution.{kind}", turn // 2)
            yield subject(SWARM, "events", "execution", kind), message.encode()


def dead_messages() -> Iterator[Message]:
    for number in range(DEAD):
        yield (
            subject(SWARM, "dead", "ready"),
            envelope("dead_lettered", "dead", "ready", number, text=TEXT * 2).encode(),
        )


def other_records(count: int, begin: int) -> Iterator[Message]:
    for number in range(begin, begin + count):
        yield f"$KV.{BUCKET}.k.{ROOT}.other.{number:064x}", b"x" * 100


def store(bus: NatsBus, messages: Iterable[Message]) -> int:
    """Each run of messages is sent without waiting but for its last one, whose answer says that all are stored."""
    count = 0

    async def send(some: tuple[Message, ...]) -> None:
        for name, data in some[:-1]:
            await bus._nc.publish(name, data)
        await bus._js.publish(*some[-1], timeout=60)

    for some in batched(messages, AT_ONCE):
        bus._loop.run(send(some))
        count += len(some)
    return count


def held(bus: NatsBus, stream: str) -> int:
    return bus._loop.run(bus._js.stream_info(stream)).state.messages


def fill_bus(bus: NatsBus, parts: set[str]) -> None:
    scoped = bus.for_swarm(SWARM)
    for bucket in SCOPED_STATE_BUCKETS:
        scoped.state(bucket).get("nothing")
        if {"state", bucket} & parts:
            assert store(bus, state_messages(bucket)) == held(bus, stream_name(SWARM, f"STATE_{bucket}"))
    if "state" not in parts:
        store(bus, [message for message in state_messages("hive-presence")][:HIVES])
    first = execution("execution.started", 0)
    scoped.events.publish(subject(SWARM, "execution", "started"), first)
    scoped.dead.publish(subject(SWARM, "dead", "ready"), envelope("dead_lettered", "dead", "ready", DEAD))
    if "events" in parts:
        assert store(bus, event_messages()) + 1 == held(bus, stream_name(SWARM, "EVENTS"))
        assert store(bus, dead_messages()) + 1 == held(bus, stream_name(SWARM, "DEAD"))


def fill_items(bus: NatsBus, client: StoreClient) -> None:
    """The items of each hive lie between the other records, as those of the live store do."""
    homes = [f"{INBOX}:item", *(f"{ROOT}:hive:hive-{hive}:inbox:item" for hive in range(HIVES))]
    each, between = ITEMS // len(homes), (RECORDS - ITEMS) // len(homes)
    for number, home in enumerate(homes):
        store(bus, other_records(between, number * between))
        for some in batched(range(number * each, (number + 1) * each), 400):
            with client.pipeline(transaction=False) as pipe:
                for item in some:
                    row = {"id": f"{item:012x}", "address": f"eng-{item % 40}@{SWARM}", "state": "done", "text": TEXT}
                    pipe.hset(f"{home}:{item:012x}", mapping=row)
                pipe.execute()


def fill_registry(client: StoreClient) -> None:
    client.hset(fence_key(SWARM, META), "layout", json.dumps({"r": 1, "v": "records"}))
    for section, count, state in (("executions", ASSUMED_LIVE, "running"), ("archive", ASSUMED_ARCHIVED, "ended")):
        for some in batched(range(count), 400):
            rows = {}
            for number in some:
                row = {"execution_id": f"{section}-{number}", "generation": 1, "state": state, "hive": "hive-1"}
                row |= {"task": f"t{number % ASSUMED_TASKS}", "name": f"engineer-{number}"}
                rows[f"{section}-{number}"] = json.dumps({"r": 1, "v": row})
            client.hset(fence_key(SWARM, section), mapping=rows)
    for some in batched(range(ASSUMED_CLAIMS), 200):
        with client.pipeline(transaction=False) as pipe:
            for number in some:
                pipe.set(f"{PREFIX}:{SWARM}:claim:t{number}", f"engineer-{number}")
                pipe.set(f"{PREFIX}:{SWARM}:claim:t{number}:generation", "1")
            pipe.execute()


def seed(url: str, parts: set[str], replicas: int = 1) -> None:
    bus = open_bus(BusConfig(backend="nats", url=url, scoped=True, replicas=replicas))
    root = open_bus(BusConfig(backend="nats", url=url, replicas=replicas))
    try:
        fill_bus(bus, parts)
        records = Answering(root, BUCKET, LOGIN_BUCKET)
        records.provision()
        records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        client = StoreClient(lambda: records)
        if "store" in parts:
            fill_items(root, client)
        if "registry" in parts:
            fill_registry(client)
    finally:
        root.close()
        bus.close()


def environment(url: str, home: Path) -> dict[str, str]:
    kept = {name: value for name, value in os.environ.items() if not name.startswith("AGENTIHOOKS_")}
    return kept | {
        KEY_ROOT: ROOT,
        "PROBE_ANSWER_S": str(ANSWER_S),
        "HOME": str(home),
        "PYTHONUNBUFFERED": "1",
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": url,
        "AGENTIHOOKS_BUS_SCOPED": "1",
        "AGENTIHOOKS_SWARM_STORE": "records",
    }


def snapshot(url: str, folder: Path, name: str, lines: TextIO, **settings: str) -> tuple[str, Path]:
    """How a snapshot in a process of its own ended, whose lines go to the report as they come, and its file."""
    out = folder / f"{name}.json"
    command = [sys.executable, "-c", RUN, str(folder / "tasks.json"), "snapshot", "--swarm", SWARM, "--out", str(out)]
    begun = time.monotonic()
    try:
        done = subprocess.run(
            command,
            env=environment(url, folder) | settings,
            cwd=Path(__file__).resolve().parents[2],
            stdout=lines,
            stderr=lines,
            timeout=CUT_S,
            check=False,
        )
        ended = f"exit {done.returncode}"
    except subprocess.TimeoutExpired:
        ended = "cut"
    print(f"snapshot {name}: {ended} after {time.monotonic() - begun:.1f} s", file=lines, flush=True)
    return ended, out


def content(path: Path) -> dict[str, Any]:
    """A snapshot without its moment and without the counters of the records, which each listing moves."""
    held = json.loads(path.read_text())
    del held["captured_ms"], held["streams"][f"KV_{BUCKET}"]
    return held


@pytest.mark.wall_clock
@pytest.mark.timeout(840)
@pytest.mark.parametrize("part", PARTS)
def test_the_steps_of_a_snapshot(tmp_path: Path, part: str) -> None:
    report = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path))) / f"work-ledger-{part}.txt"
    report.parent.mkdir(parents=True, exist_ok=True)
    tasks = [
        {"id": f"t{number}", "state": "claimed", "claimed_by": f"engineer-{number}", "claim_generation": 1}
        for number in range(ASSUMED_TASKS if "registry" in PARTS[part] else 0)
    ]
    (tmp_path / "tasks.json").write_text(json.dumps(tasks))
    with running(tmp_path / "jetstream", on_disk=True) as url, report.open("w") as lines:
        begun = time.monotonic()
        seed(url, PARTS[part])
        print(f"seeded in {time.monotonic() - begun:.0f} s", file=lines, flush=True)
        ended, out = snapshot(url, tmp_path, "waiting", lines)
        assert ended == "exit 0", report.read_text()
        again, singly = snapshot(url, tmp_path, "singly", lines, PROBE_SINGLY="1", PROBE_ANSWER_S="0")
        assert again == "exit 0", report.read_text()
        found = content(out)
        same = found == content(singly)
        kinds = Counter(row["kind"] for row in found["work"])
        print(f"same records as one request a key: {same}\nwork: {json.dumps(kinds, sort_keys=True)}", file=lines)
    assert same
    if "state" in PARTS[part]:
        assert kinds["spoke-work"] == STATE["spoke-work"][1]
    if "store" in PARTS[part]:
        assert kinds["inbox"] >= ITEMS // (HIVES + 1) * (HIVES + 1)
    if "registry" in PARTS[part]:
        assert (kinds["live-execution"], kinds["task"]) == (ASSUMED_LIVE + ASSUMED_ARCHIVED, ASSUMED_TASKS)


@contextmanager
def neighbour(url: str) -> Iterator[list[float]]:
    """The seconds each consumer took that another client made meanwhile, one after the other, as the tick does."""
    took: list[float] = []
    ended = threading.Event()

    async def make() -> None:
        nc = await nats.connect(url)
        try:
            js = nc.jetstream()
            await js.add_stream(name="NEIGHBOUR", subjects=["neighbour"], num_replicas=3)
            while not ended.is_set():
                begun = time.monotonic()
                made = await js.add_consumer("NEIGHBOUR", ConsumerConfig(inactive_threshold=5, mem_storage=True))
                took.append(time.monotonic() - begun)
                await js.delete_consumer("NEIGHBOUR", made.name)
                await asyncio.sleep(0.05)
        finally:
            await nc.close()

    with ThreadPoolExecutor(1) as pool:
        running_beside = pool.submit(asyncio.run, make())
        try:
            yield took
        finally:
            ended.set()
            running_beside.result(60)


@pytest.mark.wall_clock
@pytest.mark.timeout(840)
def test_the_inbox_state_on_three_servers(tmp_path: Path) -> None:
    """In a cluster every consumer is made by one leader in turn, which the servers of the other parts do not show."""
    report = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path))) / "work-ledger-cluster.txt"
    report.parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "tasks.json").write_text("[]")
    with cluster(tmp_path / "servers", on_disk=True) as urls, report.open("w") as lines:
        begun = time.monotonic()
        seed(urls[0], {"inbox"}, replicas=3)
        print(f"seeded in {time.monotonic() - begun:.0f} s", file=lines, flush=True)
        with neighbour(urls[1]) as took:
            time.sleep(QUIET_S)
            alone = len(took)
            ended, _ = snapshot(urls[0], tmp_path, "waiting", lines)
        for name, some in (("before", took[:alone]), ("during", took[alone:])):
            print(
                f"neighbour {name} the snapshot: {len(some)} consumers, median {median(some) * 1000:.0f} ms, "
                f"slowest {max(some) * 1000:.0f} ms",
                file=lines,
            )
    said = report.read_text()
    assert ended == "exit 0", said
    assert f"state inbox of {SWARM}: 1 consumers" in said, said
