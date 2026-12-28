"""The sweep of old parts on a real server: only while the gate says NATS, never a part in use, some at a time."""

import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from nats.aio.client import Client
from nats.errors import TimeoutError as BusTimeout
from nats.js.errors import APIError, NotFoundError

from scripts.events import nats_batch
from scripts.events.bus import StateConflict
from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.events.record_names import LAB_BUCKET, LOGIN_BUCKET
from scripts.inbox import record_sweep
from scripts.inbox import records as records_module
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.record_layout import PARTS
from scripts.inbox.record_store import Answering, RecordStore, as_redis
from scripts.inbox.record_sweep import Sweeper, Swept
from scripts.inbox.records import WRITTEN, Write
from scripts.storage.errors import StoreGone, StoreRefused, StoreSilent
from tests.events.nats_server import running

pytestmark = pytest.mark.xdist_group("nats-inbox")
ON_REDIS = "redis"
MOVING_BACK = "held records a-move"


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("sweep") / "nats") as found:
        yield found


@pytest.fixture
def bus(url: str) -> Iterator[Any]:
    opened = open_bus(BusConfig(backend="nats", url=url))
    yield opened
    opened.close()


@pytest.fixture
def records(bus: Any, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Answering:
    monkeypatch.setattr(record_sweep, "UNNAMED_MS", -1)
    found = Answering(bus, f"swarm-{abs(hash(request.node.name))}")
    found.provision()
    gate(found, ON_RECORDS)
    return found


def gate(records: Answering, side: str) -> None:
    records.run(lambda step: step.put(GATE, side.encode()))


def leave_parts(records: Answering, *keys: str) -> None:
    """500 parts of each key that no key uses any more."""
    store = RecordStore(records)
    for key in keys:
        store.transact([("hset", (key,), {"mapping": {f"f{number}": "v" for number in range(500)}})])
        store.transact([("delete", (key,), {})])


def sweep_from_the_start(records: Answering) -> None:
    """One whole round and no second one. A round that goes on where an earlier call stopped does not look at what lies
    before that place, so where one is kept that round is ended first."""
    sweeper = Sweeper(records)
    for _ in range(2 if int(records.get(record_sweep.PLACE).value or 0) else 1):
        more = True
        while more:
            found = sweeper.sweep()
            assert found is not None and not sweeper.failed
            more = found.more


@pytest.mark.parametrize("side", [ON_REDIS, MOVING_BACK, f"held {ON_REDIS} a-move"])
@pytest.mark.feature("swarm-record-sweep")
def test_nothing_is_swept_while_the_gate_does_not_say_nats(records: Answering, side: str) -> None:
    leave_parts(records, "old")
    gate(records, side)
    assert Sweeper(records).sweep() is None
    assert len(records.under(PARTS)) == 500


@pytest.mark.parametrize(
    ("name", "call"),
    [pytest.param("run", 2, id="between two steps"), pytest.param("now_ms", 102, id="inside the second step")],
)
@pytest.mark.feature("swarm-record-sweep")
def test_a_gate_that_is_held_during_a_sweep_stops_it(
    records: Answering, monkeypatch: pytest.MonkeyPatch, name: str, call: int
) -> None:
    leave_parts(records, "old")
    monkeypatch.setattr(record_sweep, "PARTS_AT_ONCE", 100)
    real, calls = getattr(records, name), list[int]()

    def holding(*args: Any) -> Any:
        calls.append(1)
        if len(calls) == call:
            gate(records, MOVING_BACK)
        return real(*args)

    monkeypatch.setattr(records, name, holding)
    sweeper = Sweeper(records)
    assert sweeper.sweep() == Swept(500, 100, True)
    assert len(records.under(PARTS)) == 400
    assert sweeper.sweep() is None
    gate(records, ON_RECORDS)
    assert sweeper.sweep() == Swept(500, 400, False)
    assert records.under(PARTS) == {}


@pytest.mark.feature("swarm-record-sweep")
def test_a_sweep_finishes_when_grouped_head_reads_do_not_answer(
    records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    leave_parts(records, "first", "second")
    client = StoreClient(lambda: records)
    live = {f"f{number}": "now" for number in range(500)}
    client.hset("live", mapping=live)
    answer = records._answer

    async def grouped(subjects: list[str], **start: int) -> tuple[dict[str, nats_batch.Last], int, int]:
        if sum(subject.startswith(f"{records._prefix}{record_sweep.HEADS}.") for subject in subjects) > 1:
            raise StoreSilent("grouped head read did not answer")
        return await answer(subjects, **start)

    monkeypatch.setattr(records, "_answer", grouped)
    sweep_from_the_start(records)
    assert client.hgetall("live") == live
    assert len(records.under(PARTS)) == len(live)


@pytest.mark.feature("swarm-record-sweep")
def test_a_part_in_use_stays_while_its_value_is_written_anew(records: Answering) -> None:
    client, done = StoreClient(lambda: records), threading.Event()
    value: dict[str, str] = {}

    def sweeping() -> int:
        sweeper, gone = Sweeper(records), 0
        while not done.is_set():
            found = sweeper.sweep()
            gone += found.gone if found else 0
        return gone

    with ThreadPoolExecutor(1) as pool:
        swept = pool.submit(sweeping)
        try:
            for turn in range(12):
                value = {f"f{number}": f"{turn}-{number}" for number in range(1200)}
                with client.pipeline() as pipe:
                    pipe.delete("big")
                    pipe.hset("big", mapping=value)
                    pipe.execute()
                assert client.hgetall("big") == value
        finally:
            done.set()
    assert swept.result() > 1200
    sweep_from_the_start(records)
    assert client.hgetall("big") == value
    assert len(records.under(PARTS)) == 1200


@pytest.mark.feature("swarm-record-sweep")
def test_a_bucket_whose_gate_is_in_another_one_follows_that_gate(bus: Any, records: Answering) -> None:
    logins = Answering(bus, f"{records.bucket}-logins")
    assert Sweeper(logins, records).sweep() is None and Sweeper(logins).sweep() is None
    logins.provision()
    leave_parts(logins, "old")
    gate(records, MOVING_BACK)
    assert Sweeper(logins, records).sweep() is None
    gate(records, ON_RECORDS)
    assert Sweeper(logins, records).sweep() == Swept(500, 500, False)


@pytest.mark.feature("swarm-record-sweep")
def test_a_call_stops_at_its_limits_and_the_next_one_goes_on(
    records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    leave_parts(records, "a", "b", "c")
    sweeper = Sweeper(records)
    assert sweeper.sweep(lambda: False) == Swept(0, 0, True)
    monkeypatch.setattr(record_sweep, "LONGEST_S", -1.0)
    assert sweeper.sweep() == Swept(0, 0, True)
    monkeypatch.setattr(record_sweep, "LONGEST_S", 20.0)
    monkeypatch.setattr(record_sweep, "UNNAMED_MS", 60_000)
    allowed = iter([True, True, False])
    assert sweeper.sweep(lambda: next(allowed)) == Swept(1000, 0, True)
    monkeypatch.setattr(record_sweep, "UNNAMED_MS", -1)
    assert sweeper.sweep() == Swept(500, 500, False)
    monkeypatch.setattr(record_sweep, "MOST", 200)
    assert sweeper.sweep() == Swept(500, 250, True)


@pytest.mark.feature("swarm-record-sweep")
@pytest.mark.parametrize("error", [StateConflict("kept changing"), APIError()], ids=["conflict", "refused batch"])
def test_a_key_that_could_not_be_changed_loses_no_later_part_in_that_call(
    records: Answering, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    leave_parts(records, "a", "b")
    run, calls = records.run, list[int]()

    def busy(body: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            with as_redis():
                raise error
        return run(body)

    monkeypatch.setattr(records, "run", busy)
    sweeper = Sweeper(records)
    assert sweeper.sweep() == Swept(1000, 500, False)
    assert {name.split(".")[1] for name in records.under(PARTS)} == {"a"}
    assert sweeper.sweep() == Swept(500, 500, False)


@pytest.mark.feature("swarm-record-sweep")
def test_parts_stored_one_after_another_are_judged_at_one_time(
    records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step stored them ahead and may still name them, so its first part must not stay alone."""
    leave_parts(records, "old")
    monkeypatch.setattr(record_sweep, "PARTS_AT_ONCE", 100)
    monkeypatch.setattr(record_sweep, "UNNAMED_MS", 60_000)
    real, calls = records.now_ms, list[int]()

    def slept_after_the_first() -> int:
        calls.append(1)
        return real() + (0 if len(calls) == 1 else 120_000)

    monkeypatch.setattr(records, "now_ms", slept_after_the_first)
    assert Sweeper(records).sweep() == Swept(500, 0, False)


@pytest.mark.feature("swarm-record-sweep")
@pytest.mark.parametrize("young", ["f000", "f299", "f499"])
def test_no_part_of_a_generation_goes_while_another_one_is_young(
    records: Answering, monkeypatch: pytest.MonkeyPatch, young: str
) -> None:
    monkeypatch.setattr(record_sweep, "UNNAMED_MS", 60_000)
    now = records.now_ms()
    for generation in ("0a", "0b"):
        ages = {
            name: 0 if (generation, name) == ("0a", young) else 3_600_000 for name in map("f{:03}".format, range(500))
        }
        records.load(
            {
                f"{PARTS}.old.{generation}.{name}": Write(b"1", notes={WRITTEN: str(now - age)})
                for name, age in ages.items()
            }
        )
    assert Sweeper(records).sweep() == Swept(1000, 500, False)
    assert {name.split(".")[2] for name in records.under(PARTS)} == {"0a"} and len(records.under(PARTS)) == 500


@pytest.mark.feature("swarm-record-sweep")
def test_a_sweep_over_more_names_than_a_page_never_lists_every_part(
    records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    leave_parts(records, "a", "b", "c")
    monkeypatch.setattr(records_module, "PAGE", 100)
    publish, asked = Client.publish, list[dict[str, Any]]()

    async def noted(self: Client, subject: str, payload: bytes = b"", *args: Any, **kwargs: Any) -> None:
        if ".STREAM.INFO." in subject:
            asked.append(json.loads(payload or b"{}"))
        await publish(self, subject, payload, *args, **kwargs)

    stored, sizes = records.stored, list[int]()

    def page(begin: int) -> tuple[dict[str, int], int]:
        names, after = stored(begin)
        sizes.append(len(names))
        return names, after

    monkeypatch.setattr(Client, "publish", noted)
    monkeypatch.setattr(records, "stored", page)
    assert Sweeper(records).sweep() == Swept(1500, 1500, False)
    root = f"$KV.{records.bucket}."
    assert [body for body in asked if body.get("subjects_filter") in (f"{root}>", f"{root}{PARTS}.>")] == []
    assert len(sizes) >= 15 and max(sizes) == 100
    assert records.under(PARTS) == {}


@pytest.mark.feature("swarm-record-sweep")
def test_a_new_sweeper_goes_on_where_the_last_one_stopped(records: Answering, monkeypatch: pytest.MonkeyPatch) -> None:
    leave_parts(records, "a", "b", "c")
    monkeypatch.setattr(record_sweep, "UNNAMED_MS", 60_000)
    allowed = iter([True, False])
    assert Sweeper(records).sweep(lambda: next(allowed)) == Swept(500, 0, True)
    assert Sweeper(records).sweep() == Swept(1000, 0, False)
    assert Sweeper(records).sweep() == Swept(1500, 0, False)


@pytest.mark.feature("swarm-record-sweep")
def test_a_call_that_fails_says_why_and_the_next_one_goes_on_from_its_last_page(
    records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    leave_parts(records, "a", "b")
    monkeypatch.setattr(records_module, "PAGE", 100)
    stored, begins = records.stored, list[int]()

    def third_fails(begin: int) -> tuple[dict[str, int], int]:
        begins.append(begin)
        if len(begins) == 3:
            raise BusTimeout
        return stored(begin)

    monkeypatch.setattr(records, "stored", third_fails)
    with pytest.raises(StoreSilent):
        Sweeper(records).sweep()
    assert Sweeper(records).sweep() is not None
    assert begins[3] == begins[2] > begins[1]
    assert records.under(PARTS) == {}


@pytest.mark.feature("swarm-record-sweep")
def test_pages_that_run_out_of_time_still_get_past_every_name(
    records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = [f"{PARTS}.old.0a.{number}" for number in range(20)]
    records.load({name: Write(b"1") for name in held})
    monkeypatch.setattr(nats_batch, "PAGE_S", -1.0)
    pages, after = list[list[str]](), 1
    while after:
        names, after = records.stored(after)
        pages.append([*names])
    assert pages == [[GATE], *([name] for name in held)]


@pytest.mark.feature("swarm-record-sweep")
@pytest.mark.parametrize("young", ["f000", "f499"])
def test_a_generation_cut_by_a_page_end_is_judged_whole(
    records: Answering, monkeypatch: pytest.MonkeyPatch, young: str
) -> None:
    monkeypatch.setattr(records_module, "PAGE", 100)
    monkeypatch.setattr(record_sweep, "UNNAMED_MS", 60_000)
    now = records.now_ms()
    ages = {name: 0 if name == young else 3_600_000 for name in map("f{:03}".format, range(500))}
    records.load({f"{PARTS}.old.0a.{name}": Write(b"1", notes={WRITTEN: str(now - age)}) for name, age in ages.items()})
    assert Sweeper(records).sweep() == Swept(500, 0, False)
    assert len(records.under(PARTS)) == 500


@pytest.mark.feature("swarm-record-sweep")
def test_two_sweeps_at_once_remove_the_unused_parts_and_no_other(
    url: str, records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(record_sweep, "PARTS_AT_ONCE", 50)
    leave_parts(records, *"abcdef")
    client = StoreClient(lambda: records)
    buses = [open_bus(BusConfig(backend="nats", url=url)) for _ in range(2)]
    ready = threading.Barrier(3)

    def sweeping(bus: Any) -> int:
        sweeper, gone = Sweeper(Answering(bus, records.bucket)), 0
        ready.wait(10)
        for _ in range(6):
            found = sweeper.sweep()
            assert found is not None and not sweeper.failed
            gone += found.gone
        return gone

    value: dict[str, str] = {}
    try:
        with ThreadPoolExecutor(2) as pool:
            swept = [pool.submit(sweeping, bus) for bus in buses]
            ready.wait(10)
            for turn in range(6):
                value = {f"f{number}": f"{turn}-{number}" for number in range(1200)}
                with client.pipeline() as pipe:
                    pipe.delete("kept")
                    pipe.hset("kept", mapping=value)
                    pipe.execute()
                assert client.hgetall("kept") == value
            assert sum(each.result() for each in swept) >= 3000
    finally:
        for bus in buses:
            bus.close()
    sweep_from_the_start(records)
    assert client.hgetall("kept") == value
    assert {name.split(".")[1] for name in records.under(PARTS)} == {"kept"} and len(records.under(PARTS)) == 1200


@pytest.mark.feature("swarm-record-sweep")
def test_a_key_that_fails_does_not_keep_the_next_ones_from_their_sweep(
    records: Answering, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    leave_parts(records, "a", "b", "c")
    records.load({"k.a": Write(b"no json")})
    run = records.run

    def failing(body: Any) -> Any:
        if body.args[0] == "b":
            raise StoreRefused("not this one")
        return run(body)

    monkeypatch.setattr(records, "run", failing)
    Sweeper(records).report()
    said = capsys.readouterr()
    assert "looked at 1000, removed 500, none waiting" in said.out
    assert "left out 2 keys, a for JSONDecodeError" in said.err
    assert {name.split(".")[1] for name in records.under(PARTS)} == {"a", "b"}


@pytest.mark.feature("swarm-record-sweep")
@pytest.mark.parametrize(
    ("error", "ends"),
    [(BusTimeout(), True), (NotFoundError(), True), (APIError(), False)],
    ids=["timeout", "missing bucket", "one refused batch"],
)
def test_only_what_fails_for_every_key_ends_the_call(
    records: Answering, monkeypatch: pytest.MonkeyPatch, error: Exception, ends: bool
) -> None:
    leave_parts(records, "a", "b")

    def failing(body: Any) -> Any:
        with as_redis():
            raise error

    monkeypatch.setattr(records, "run", failing)
    sweeper = Sweeper(records)
    if isinstance(error, BusTimeout):
        with pytest.raises(StoreSilent):
            sweeper.sweep()
    else:
        assert sweeper.sweep() == (None if ends else Swept(1000, 0, False))
    assert len(sweeper.failed) == (0 if ends else 2)


@pytest.mark.feature("swarm-record-sweep")
def test_a_server_that_does_not_answer_is_an_error(records: Answering, monkeypatch: pytest.MonkeyPatch) -> None:
    def gone(key: str) -> Any:
        raise StoreGone("nats is unreachable")

    monkeypatch.setattr(records, "get", gone)
    with pytest.raises(StoreGone, match="unreachable"):
        Sweeper(records).sweep()


@pytest.mark.feature("swarm-record-sweep")
def test_each_call_logs_one_line_and_none_for_a_bucket_it_passes_over(
    records: Answering, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    leave_parts(records, "old")
    monkeypatch.setattr(record_sweep, "MOST", 250)
    sweeper = Sweeper(records)
    sweeper.report()
    sweeper.report()
    gate(records, ON_REDIS)
    sweeper.report()
    assert capsys.readouterr().out.splitlines() == [
        f"record sweep: {records.bucket} looked at 500, removed 250, more waiting",
        f"record sweep: {records.bucket} looked at 500, removed 250, none waiting",
    ]


@pytest.mark.feature("swarm-record-sweep")
def test_a_sweep_that_fails_is_logged_and_the_next_bucket_is_still_swept(
    records: Answering, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def down(key: str) -> Any:
        raise StoreGone("nats is unreachable")

    leave_parts(records, "old")
    broken = Answering(records.bus, "broken")
    monkeypatch.setattr(broken, "get", down)
    record_sweep.Sweeps(lambda: [Sweeper(broken), Sweeper(records)]).run()
    said = capsys.readouterr()
    assert said.err == "record sweep: broken failed: StoreGone: nats is unreachable\n"
    assert records.under(PARTS) == {} and "removed 500" in said.out


@pytest.mark.feature("swarm-record-sweep")
def test_the_buckets_are_opened_again_until_nats_answers(
    records: Answering, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    leave_parts(records, "old")
    monkeypatch.setattr(record_sweep, "open_records", lambda: records)
    opened: list[int] = []

    def open_them() -> list[Sweeper]:
        opened.append(1)
        if len(opened) == 1:
            raise OSError("no route")
        return record_sweep.hub_sweepers()

    sweeps = record_sweep.Sweeps(open_them)
    for _ in range(3):
        sweeps.run()
    assert capsys.readouterr().err == "record sweep: StoreGone: nats is unreachable: no route\n"
    assert opened == [1, 1] and records.under(PARTS) == {}


@pytest.mark.feature("swarm-record-sweep")
def test_the_hub_sweeps_the_labs_bucket_by_its_own_gate(
    records: Answering, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(record_sweep, "open_records", lambda: records)
    swarm, lab = record_sweep.hub_sweepers()
    assert (swarm.records, lab.records.bucket) == (records, LAB_BUCKET)
    lab.records.provision()
    leave_parts(Answering(records.bus, LAB_BUCKET), "old")
    lab.report()
    assert capsys.readouterr().out == ""
    lab.records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    gate(records, ON_REDIS)
    lab.report()
    assert capsys.readouterr().out == f"record sweep: {LAB_BUCKET} looked at 500, removed 500, none waiting\n"


@pytest.mark.feature("swarm-record-sweep")
def test_the_login_bucket_follows_the_gate_of_the_swarms_keys(
    records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    both = Answering(records.bus, records.bucket, LOGIN_BUCKET)
    monkeypatch.setattr(record_sweep, "open_records", lambda: both)
    [sweeper] = record_sweep.login_sweepers()
    assert (sweeper.records.bucket, sweeper.gate) == (LOGIN_BUCKET, both)
