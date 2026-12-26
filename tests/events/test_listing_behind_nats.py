"""Lists records right after thousands were written, while one of the three servers of their bucket is behind the leader.

Whether that server is the one asked is chance, so a few rounds stand here. The runs with many, on the code before and
after the repair, are named in issue 16865; the last three tests hold the repair without chance."""

import asyncio
import json
import os
import signal
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from nats.errors import Error as NatsError
from nats.errors import TimeoutError as BusTimeout
from nats.js import api

from scripts.events import nats, nats_batch
from scripts.events.config import BusConfig
from scripts.inbox.records import WRITTEN, Records, Write, key_of
from tests.events import nats_server

BUCKET = "listing-proof"
STREAM, PREFIX = f"KV_{BUCKET}", f"$KV.{BUCKET}."
COUNT = 3000
ROUNDS, FROZEN_ROUNDS = 2, 1
VALUE = b"x" * 300
RUN_S, REST_S = 0.004, 0.03
SETTLE_S = 60
ASKED_S = 0.05
UNGUARDED = ("raw direct", "raw consumer")

Listing = Callable[[Any, str, str], int]
ROUTER = 1


async def _raw_page(nc: Any, asked: dict[str, Any], answered: list[str]) -> tuple[int, int, bool]:
    """How many records one direct answer brings, the sequence after the last one and whether it says more are left."""
    answers, traces = await nc.subscribe(nc.new_inbox()), await nc.subscribe(nc.new_inbox())
    try:
        trace = {"Nats-Trace-Dest": traces.subject}
        body = json.dumps(asked).encode()
        await nc.publish(f"$JS.API.DIRECT.GET.{STREAM}", body, reply=answers.subject, headers=trace)
        found, after = 0, asked["seq"]
        while not (headers := (await answers.next_msg(timeout=5)).headers or {}).get("Status"):
            found, after = found + 1, int(headers["Nats-Sequence"]) + 1
        assert headers["Status"] in ("204", "404"), headers
        with suppress(BusTimeout):
            while True:
                one = json.loads((await traces.next_msg(timeout=0.3)).data)
                events = one.get("events") or []
                passed = [event.get("name") for event in events if event["type"] == "eg" and event["kind"] == ROUTER]
                answered.append(f"{one['server']['name']} got it" + (f", passed it to {passed}" if passed else ""))
        return found, after, int(headers.get("Nats-Num-Pending", 0)) > 0
    finally:
        await answers.unsubscribe()
        await traces.unsubscribe()


async def _raw_direct(nc: Any, root: str, answered: list[str]) -> int:
    """How many records a listing by sequence brings that ends once a server says that it has no more, as the listing
    of the antoncore test did. The message trace names the servers the request went through; the one that did not pass
    it on answered."""
    total, after, more = 0, 1, True
    while more:
        asked = {"seq": after, "next_by_subj": f"{PREFIX}{root}.>", "batch": 1000, "max_bytes": 8 << 20}
        found, after, more = await _raw_page(nc, asked, answered)
        total += found
    return total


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
        create, answer = nats_batch._consumer, Records._answer

        async def consumer(*args: Any) -> Any:
            sub, info = await create(*args)
            self.answered.append(f"consumer on {info['cluster']['leader']}")
            return sub, info

        def described(request: Callable[..., Any]) -> Callable[..., Any]:
            async def noted(subject: str, *args: Any, **more: Any) -> Any:
                reply = await request(subject, *args, **more)
                if ".STREAM.INFO." in subject:
                    info = json.loads(reply.data)
                    cluster, held = info.get("cluster") or {}, (info.get("state") or {}).get("last_seq")
                    others = cluster.get("replicas") or []
                    heard = {one["name"]: round(one.get("active", 0) / 1e9, 1) for one in others}
                    self.answered.append(f"one at {held} names {cluster.get('leader')}, seconds since others {heard}")
                return reply

            return noted

        async def direct(*args: Any, **start: int) -> Any:
            found = await answer(*args, **start)
            self.answered.append(f"direct from a server at {found[1]}")
            return found

        monkeypatch.setattr(nats_batch, "_consumer", consumer)
        for bus in self.buses.values():
            monkeypatch.setattr(bus._nc, "request", described(bus._nc.request))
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
    assert not {name for name in short if not any(way in name for way in UNGUARDED)}, short


@pytest.mark.timeout(600)
@pytest.mark.feature("record-listing-whole-or-refused")
def test_no_listing_is_short_when_the_leader_was_frozen_and_wakes_after_another_took_over(proof: _Proof) -> None:
    """The former leader finds the request waiting when it wakes, before it hears of the new one."""
    ways = ["names", "notes"]
    try:
        for number in range(FROZEN_ROUNDS):
            for way in ways:
                old = proof.fresh()
                other = next(name for name in proof.pids if name != old)
                root = f"frozen-{number}-{ways.index(way)}"
                os.kill(proof.pids[old], signal.SIGSTOP)
                with ThreadPoolExecutor(1) as pool:
                    try:
                        new = _settled(proof.buses[other], old)
                        _write(proof.direct[new], root)
                        case = "a former leader"
                        asked = pool.submit(proof.listed, way, number, root, old, case, leader=new, slow=old)
                        time.sleep(ASKED_S)
                    finally:
                        os.kill(proof.pids[old], signal.SIGCONT)
                    asked.result(60)
    finally:
        counts = proof.close()
    assert not _short(counts), counts


def _described(monkeypatch: pytest.MonkeyPatch, *clusters: dict[str, Any]) -> Any:
    """A connection whose stream is described by these answers in turn, each with its place as the last sequence."""
    left = list(enumerate(clusters, 1))

    async def request(*_: Any, **__: Any) -> SimpleNamespace:
        place, cluster = left.pop(0) if len(left) > 1 else left[0]
        return SimpleNamespace(data=json.dumps({"state": {"last_seq": place}, "cluster": cluster}).encode())

    async def sleep(_: float) -> None:
        return None

    monkeypatch.setattr(nats_batch.asyncio, "sleep", sleep)
    return SimpleNamespace(_nc=SimpleNamespace(request=request), _prefix="$JS.API")


def _cluster(leader: str, *active_s: float) -> dict[str, Any]:
    return {"leader": leader, "replicas": [{"name": str(at), "active": int(s * 1e9)} for at, s in enumerate(active_s)]}


@pytest.mark.feature("record-listing-whole-or-refused")
@pytest.mark.parametrize("silent", [(3, 3), (9, 60), (1, 3, 3, 3)], ids=["just", "long", "one of four"])
def test_a_leader_most_servers_did_not_answer_for_three_seconds_is_asked_again(
    monkeypatch: pytest.MonkeyPatch, silent: tuple[float, ...]
) -> None:
    js = _described(monkeypatch, _cluster("old", *silent), _cluster("new", 0, 0))
    assert asyncio.run(nats_batch.newest(js, "S")) == (2, "new")
    with pytest.raises(BusTimeout):
        asyncio.run(nats_batch.newest(_described(monkeypatch, _cluster("old", *silent)), "S"))


@pytest.mark.feature("record-listing-whole-or-refused")
def test_a_server_that_names_another_as_the_leader_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """It lost the lead while it answered: it gives what it held itself and lists the leader among the others."""
    lost = {"leader": "new", "replicas": [{"name": "new", "active": 0}, {"name": "third", "active": 0}]}
    js = _described(monkeypatch, lost, _cluster("new", 0, 0))
    assert asyncio.run(nats_batch.newest(js, "S")) == (2, "new")


@pytest.mark.feature("record-listing-whole-or-refused")
@pytest.mark.parametrize("active", [(), (2.9, 60), (1, 1), (1, 2, 60)], ids=["alone", "one gone", "all", "of four"])
def test_a_leader_most_servers_follow_is_believed_at_once(
    monkeypatch: pytest.MonkeyPatch, active: tuple[float, ...]
) -> None:
    js = _described(monkeypatch, _cluster("lead", *active), _cluster("later"))
    assert asyncio.run(nats_batch.newest(js, "S")) == (1, "lead")


@pytest.mark.feature("record-listing-whole-or-refused")
@pytest.mark.parametrize("size", [10, 3])
def test_a_page_from_a_server_behind_the_leader_goes_on_to_what_the_leader_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    """The consumers read a second stream that holds the first two of the four records, under the same sequences."""
    create, behind = nats_batch._consumer, "BEHIND"

    async def elsewhere(js: Any, _: str, *rest: Any) -> tuple[Any, dict[str, Any]]:
        sub, info = await create(js, behind, *rest)
        return sub, {**info, "cluster": {"leader": "behind"}}

    with nats_server.running(tmp_path / "one") as url:
        bus: Any = nats.open_bus(BusConfig(backend="nats", url=url))

        def store(subject: str) -> int:
            return bus._loop.run(bus._js.publish(subject, b"")).seq

        def page(begin: int) -> tuple[list[str], int]:
            found, after = bus._loop.run(nats_batch.page_from(bus._js, "WHOLE", "whole.>", begin, size))
            return [*found], after

        try:
            bus._loop.run(bus._js.add_stream(name="WHOLE", subjects=["whole.>"]))
            moved = api.SubjectTransform(src="copy.>", dest="whole.>")
            bus._loop.run(bus._js.add_stream(name=behind, subjects=["copy.>"], subject_transform=moved))
            names = [f"whole.{number}" for number in range(4)]
            assert [store(name) for name in names] == [1, 2, 3, 4]
            assert [store(f"copy.{number}") for number in range(2)] == [1, 2]
            monkeypatch.setattr(nats_batch, "_consumer", elsewhere)
            with pytest.raises(BusTimeout):
                page(1)
            with ThreadPoolExecutor(1) as pool:
                read = pool.submit(page, 1)
                with pytest.raises(TimeoutError):
                    read.result(0.5)
                assert [store(f"copy.{number}") for number in (2, 3)] == [3, 4]
                found, after = read.result(10)
            assert (found, after) == ((names, 0) if size == 10 else (names[:3], 4))
            assert after == 0 or page(after) == (names[3:], 0)
        finally:
            bus.close()
