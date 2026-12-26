"""Lists records right after thousands were written, while one of the three servers of their bucket is behind the leader."""

import asyncio
import json
import os
import signal
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import pytest
from nats.errors import Error as NatsError
from nats.errors import TimeoutError as BusTimeout

from scripts.events import nats, nats_batch
from scripts.events.config import BusConfig
from scripts.inbox.records import WRITTEN, Records, Write, key_of
from tests.events import nats_server

BUCKET = "listing-proof"
STREAM, PREFIX = f"KV_{BUCKET}", f"$KV.{BUCKET}."
COUNT = 3000
ROUNDS = int(os.environ.get("LISTING_ROUNDS", "8"))
FROZEN_ROUNDS = int(os.environ.get("LISTING_FROZEN_ROUNDS", "3"))
VALUE = b"x" * 300
RUN_S, REST_S = 0.004, 0.03
SETTLE_S = 60
UNGUARDED = ("raw direct", "raw consumer")

Listing = Callable[[Any, str, str], int]
ROUTER = 1


async def _raw_direct(nc: Any, root: str, answered: list[str]) -> int:
    """How many records one direct answer brings, as the listing of the antoncore test took it. The message trace names
    the server that answered: the one that handed the request to something else than a route."""
    answers, traces = await nc.subscribe(nc.new_inbox()), await nc.subscribe(nc.new_inbox())
    try:
        asked = json.dumps({"multi_last": [f"{PREFIX}{root}.>"], "max_bytes": 8 << 20}).encode()
        trace = {"Nats-Trace-Dest": traces.subject}
        await nc.publish(f"$JS.API.DIRECT.GET.{STREAM}", asked, reply=answers.subject, headers=trace)
        found = 0
        while not (headers := (await answers.next_msg(timeout=5)).headers or {}).get("Status"):
            found += 1
        answered.append(f"it ended with {dict(headers)}")
        with suppress(BusTimeout):
            while True:
                one = json.loads((await traces.next_msg(timeout=0.5)).data)
                if any(event["type"] == "eg" and event["kind"] != ROUTER for event in one.get("events") or []):
                    answered.append(f"direct from {one['server']['name']}")
        return found
    finally:
        await answers.unsubscribe()
        await traces.unsubscribe()


async def _raw_consumer(js: Any, root: str) -> int:
    """How many records a consumer says there are when it is made, which is where a plain watch of a bucket ends."""
    sub, info = await nats_batch._consumer(js, STREAM, [f"{PREFIX}{root}.>"], True, False)
    await nats_batch._end(js, STREAM, sub, info)
    return info["num_pending"] + info["delivered"]["consumer_seq"]


async def _wildcard(js: Any, root: str) -> int:
    return len(await nats_batch.last_per_subject(js, STREAM, [f"{PREFIX}{root}.>"]))


def _pages(records: Records, root: str) -> int:
    begin, found = 1, dict[str, int]()
    while begin:
        names, begin = records.stored(begin)
        found |= names
    return sum(name.startswith(f"{root}.") for name in found)


LISTINGS: dict[str, Listing] = {
    "raw direct": lambda on, at, root: on.run(at, lambda bus: _raw_direct(bus._nc, root, on.answered)),
    "raw consumer": lambda on, at, root: on.run(at, lambda bus: _raw_consumer(bus._js, root)),
    "under": lambda on, at, root: len(on.direct[at].under(root)),
    "notes": lambda on, at, root: len(on.direct[at].notes(root)),
    "names": lambda on, at, root: len(on.direct[at].names(root)),
    "under by consumer": lambda on, at, root: len(on.consumer[at].under(root)),
    "notes by consumer": lambda on, at, root: len(on.consumer[at].notes(root)),
    "written by consumer": lambda on, at, root: len(on.consumer[at].written([f"{root}.*"])),
    "stored": lambda on, at, root: _pages(on.direct[at], root),
    "wildcard": lambda on, at, root: on.run(at, lambda bus: _wildcard(bus._js, root)),
}


def _write(records: Records, root: str) -> None:
    records.load({key_of(root, str(number)): Write(VALUE, notes={WRITTEN: "7"}) for number in range(COUNT)})


def _info(bus: Any) -> Any:
    return bus._loop.run(bus._js.stream_info(STREAM))


def _settled(bus: Any, not_led_by: str = "") -> str:
    """The leader's name once it names one and every other server says it holds what the leader does."""
    stop = time.monotonic() + SETTLE_S
    while time.monotonic() < stop:
        try:
            cluster = _info(bus).cluster
            others = cluster.replicas or []
            if cluster.leader not in (None, "", not_led_by) and (
                not_led_by or (len(others) == 2 and all(one.current and not one.lag for one in others))
            ):
                return cluster.leader
        except (NatsError, asyncio.TimeoutError):
            pass
        time.sleep(0.05)
    raise AssertionError(f"{STREAM} did not settle in {SETTLE_S}s")


@contextmanager
def _slowed(pid: int) -> Iterator[None]:
    """The process runs RUN_S out of each RUN_S + REST_S, so it goes on being behind while it answers."""
    done = threading.Event()

    def beat() -> None:
        while not done.is_set():
            os.kill(pid, signal.SIGCONT)
            time.sleep(RUN_S)
            os.kill(pid, signal.SIGSTOP)
            done.wait(REST_S)
        os.kill(pid, signal.SIGCONT)

    thread = threading.Thread(target=beat)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


class _Proof:
    def __init__(self, folder: Path, servers: nats_server.Servers, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder, self.rows = folder, list[dict[str, Any]]()
        self.pids = {f"{nats_server.CLUSTER}-{at}": servers._processes[url].pid for at, url in enumerate(servers)}
        self.buses: dict[str, Any] = {
            f"{nats_server.CLUSTER}-{at}": nats.open_bus(BusConfig(backend="nats", url=url, replicas=3))
            for at, url in enumerate(servers)
        }
        self.direct = {name: Records(bus, BUCKET) for name, bus in self.buses.items()}
        self.consumer = {name: Records(bus, BUCKET) for name, bus in self.buses.items()}
        for records in self.consumer.values():
            monkeypatch.setattr(records, "_direct", False)
        self.answered = list[str]()
        create, led, answer = nats_batch._consumer, nats_batch._led, Records._answer

        async def consumer(*args: Any) -> Any:
            sub, info = await create(*args)
            self.answered.append(f"consumer on {info['cluster']['leader']}")
            return sub, info

        async def leader(*args: Any) -> Any:
            info = await led(*args)
            self.answered.append(f"leader {info['cluster']['leader']} at {info['state']['last_seq']}")
            return info

        async def direct(*args: Any, **start: int) -> Any:
            found = await answer(*args, **start)
            self.answered.append(f"direct from a server at {found[1]}")
            return found

        monkeypatch.setattr(nats_batch, "_consumer", consumer)
        monkeypatch.setattr(nats_batch, "_led", leader)
        monkeypatch.setattr(Records, "_answer", direct)

    def run(self, at: str, call: Callable[[Any], Any]) -> Any:
        return self.buses[at]._loop.run(call(self.buses[at]))

    def fresh(self) -> str:
        """The leader of the emptied bucket once all three servers hold the same."""
        any_bus = next(iter(self.buses.values()))
        _settled(any_bus)
        any_bus._loop.run(any_bus._js.purge_stream(STREAM))
        return _settled(any_bus)

    def listed(self, way: str, number: int, root: str, reader: str, case: str, **more: Any) -> None:
        self.answered.clear()
        since = time.monotonic()
        found: int | None = None
        try:
            found = LISTINGS[way](self, reader, root)
            said = "whole" if found == COUNT else "short"
        except (BusTimeout, NatsError, asyncio.TimeoutError, RuntimeError) as error:
            said = f"refused, {type(error).__name__}"
        seen = [key for key, _ in Counter(self.answered).most_common(6)]
        took = round(time.monotonic() - since, 2)
        self.rows.append(
            {"case": case, "way": way, "round": number, "found": found, "said": said, "took_s": took}
            | {"asked_through": reader, "answered": seen, **more}
        )

    def close(self) -> dict[str, Counter[str]]:
        counts: dict[str, Counter[str]] = {}
        for row in self.rows:
            counts.setdefault(f"{row['case']}, {row['way']}", Counter())[row["said"].partition(",")[0]] += 1
        for name, count in counts.items():
            print(f"LISTING | {name}: {dict(count)}")
        for row in self.rows:
            if row["said"] != "whole":
                print(f"LISTING | {json.dumps(row)}")
        folder = Path(os.environ.get("PROOF_REPORT_DIR", self.folder))
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "listing-behind.jsonl").open("a") as out:
            out.writelines(f"{json.dumps(row)}\n" for row in self.rows)
        for bus in self.buses.values():
            bus.close()
        return counts


@pytest.fixture
def proof(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Proof]:
    with nats_server.cluster(tmp_path / "cluster") as servers:
        found = _Proof(tmp_path, servers, monkeypatch)
        next(iter(found.direct.values())).provision(replicas=3)
        yield found


def _short(counts: dict[str, Counter[str]]) -> dict[str, int]:
    return {name: count["short"] for name, count in counts.items() if count["short"]}


@pytest.mark.timeout(600)
@pytest.mark.feature("record-listing-whole-or-refused")
def test_no_listing_is_short_right_after_thousands_of_writes_while_a_server_is_behind(proof: _Proof) -> None:
    try:
        for number in range(ROUNDS):
            for way in LISTINGS:
                leader = proof.fresh()
                slow = sorted(name for name in proof.pids if name != leader)[number % 2]
                root = f"behind-{number}-{list(LISTINGS).index(way)}"
                os.kill(proof.pids[slow], signal.SIGSTOP)
                try:
                    _write(proof.direct[leader], root)
                finally:
                    os.kill(proof.pids[slow], signal.SIGCONT)
                with _slowed(proof.pids[slow]):
                    proof.listed(way, number, root, slow, "a server behind", leader=leader, slow=slow)
    finally:
        counts = proof.close()
    short = _short(counts)
    assert any(way in name for name in short for way in UNGUARDED), f"no server was behind: {counts}"
    assert not {name for name in short if not any(way in name for way in UNGUARDED)}, short


@pytest.mark.timeout(600)
@pytest.mark.feature("record-listing-whole-or-refused")
def test_no_listing_is_short_when_the_leader_was_frozen_and_wakes_after_another_took_over(proof: _Proof) -> None:
    ways = ["names", "under", "notes", "under by consumer", "wildcard"]
    try:
        for number in range(FROZEN_ROUNDS):
            for way in ways:
                old = proof.fresh()
                other = next(name for name in proof.pids if name != old)
                root = f"frozen-{number}-{ways.index(way)}"
                os.kill(proof.pids[old], signal.SIGSTOP)
                try:
                    new = _settled(proof.buses[other], old)
                    _write(proof.direct[new], root)
                finally:
                    os.kill(proof.pids[old], signal.SIGCONT)
                proof.listed(way, number, root, old, "a former leader", leader=new, slow=old)
    finally:
        counts = proof.close()
    assert not _short(counts), counts
