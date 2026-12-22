import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from nats.errors import TimeoutError as BusTimeout

from scripts.events.bus import StateConflict
from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox.records import Record, Records, Step, Write, key_of, parts_of
from tests.events.nats_server import cluster, running

pytestmark = pytest.mark.xdist_group("nats-inbox")


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with running(tmp_path / "nats") as found:
        yield found


@pytest.fixture
def bus(url: str) -> Iterator[Any]:
    opened = open_bus(BusConfig(backend="nats", url=url))
    yield opened
    opened.close()


@pytest.fixture
def records(bus: Any) -> Records:
    found = Records(bus, "inbox-proof")
    found.provision()
    return found


def put(records: Records, **values: bytes) -> None:
    def body(step: Step) -> None:
        for key, value in values.items():
            step.put(key, value)

    records.run(body)


def values(records: Records, *keys: str) -> list[bytes | None]:
    return [records.get(key).value for key in keys]


def test_a_step_stores_all_its_records_or_none(records: Records) -> None:
    put(records, item=b"pending", pool=b"1")
    step = Step(records)
    step.put("item", b"claimed")
    step.put("pool", b"0")
    step.put("new", b"x")
    put(records, pool=b"2")
    with pytest.raises(StateConflict):
        records.commit(step)
    assert values(records, "item", "pool", "new") == [b"pending", b"2", None]


def test_a_record_a_step_only_read_must_not_have_changed(records: Records) -> None:
    put(records, item=b"pending", owner=b"nobody")
    step = Step(records)
    assert step.get("owner") == b"nobody"
    assert step.get("missing") is None
    step.put("item", b"delivered")
    put(records, owner=b"pump")
    with pytest.raises(StateConflict):
        records.commit(step)
    assert values(records, "item") == [b"pending"]


def test_a_record_a_step_read_as_missing_must_still_be_missing(records: Records) -> None:
    step = Step(records)
    assert step.get("reservation") is None
    step.put("item", b"delivered")
    put(records, reservation=b"held")
    with pytest.raises(StateConflict):
        records.commit(step)
    assert values(records, "item") == [None]


def test_racing_claims_from_two_connections_take_each_item_once(url: str, records: Records) -> None:
    put(records, waiting=",".join(str(number) for number in range(60)).encode())
    others = [open_bus(BusConfig(backend="nats", url=url)) for _ in range(4)]

    def drain(bus: Any) -> list[str]:
        mine = Records(bus, "inbox-proof")
        taken: list[str] = []

        def claim(step: Step) -> str:
            waiting = (step.get("waiting") or b"").decode().split(",")
            if waiting == [""]:
                return ""
            step.put("waiting", ",".join(waiting[1:]).encode())
            step.put(key_of("item", waiting[0]), b"claimed")
            return waiting[0]

        while True:
            try:
                found = mine.run(claim)
            except StateConflict:
                continue
            if not found:
                return taken
            taken.append(found)

    try:
        with ThreadPoolExecutor(len(others)) as pool:
            claimed = [item for taken in pool.map(drain, others) for item in taken]
    finally:
        for bus in others:
            bus.close()
    assert sorted(claimed, key=int) == [str(number) for number in range(60)]
    assert len(records.under("item")) == 60


def test_a_dropped_record_reads_missing_and_can_be_written_again(records: Records) -> None:
    put(records, item=b"one")
    records.run(lambda step: step.drop("item"))
    assert values(records, "item") == [None]
    put(records, item=b"two")
    assert values(records, "item") == [b"two"]


def test_a_record_with_a_life_ends_and_a_rewrite_without_one_keeps_it(records: Records) -> None:
    def body(step: Step) -> None:
        step.put("closed", b"x", life_s=1)
        step.put("reopened", b"x", life_s=1)

    records.run(body)
    put(records, reopened=b"open")
    stop = time.monotonic() + 15
    while records.get("closed").value is not None and time.monotonic() < stop:
        time.sleep(0.1)
    assert values(records, "closed", "reopened") == [None, b"open"]


def test_records_under_a_key_leave_out_other_keys_and_dropped_ones(records: Records) -> None:
    address = "eng-1@sw.eu"
    names = [key_of("open", address, "a"), key_of("open", address, "b"), key_of("open", "eng-10@sw", "c")]

    def body(step: Step) -> None:
        for name in names:
            step.put(name, name.encode())

    records.run(body)
    records.run(lambda step: step.drop(names[1]))
    assert {key: found.value for key, found in records.under("open", address).items()} == {names[0]: names[0].encode()}
    assert parts_of(names[0]) == ["open", address, "a"]


def test_many_records_come_in_one_answer_unless_its_server_lags(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [f"r{number}" for number in range(1100)]
    records.load({name: Write(name.encode()) for name in names})
    records.run(lambda step: step.drop("r7"))
    put(records, other=b"later")
    single: list[str] = []
    from_leader = records._from_leader

    async def noted(keys: list[str]) -> list[Any]:
        single.extend(keys)
        return await from_leader(keys)

    monkeypatch.setattr(records, "_from_leader", noted)
    found = records.many([*names, "missing"])
    assert single == []
    assert {name: held.value for name, held in found.items() if held.value is not None} == {
        name: name.encode() for name in names if name != "r7"
    }
    assert found["r7"].revision > 0 and found["missing"] == Record(None, 0)

    async def ahead() -> int:
        return 10**9

    monkeypatch.setattr(records, "_newest", ahead)
    assert records.many(names) == {name: found[name] for name in names} and single == names


def test_a_record_over_the_payload_limit_is_stored_compressed(records: Records) -> None:
    text = b"a long message " * 100_000
    put(records, item=text)
    assert values(records, "item") == [text]


def test_a_commit_whose_answer_was_lost_is_settled_by_its_own_mark(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    publish = records._publish

    async def lost_after(messages: Any, name: str) -> None:
        await publish(messages, name)
        raise BusTimeout

    async def lost_before(messages: Any, name: str) -> None:
        raise BusTimeout

    with monkeypatch.context() as patch:
        patch.setattr(records, "_publish", lost_after)
        put(records, item=b"stored")
    assert values(records, "item") == [b"stored"]
    with monkeypatch.context() as patch:
        patch.setattr(records, "_publish", lost_before)
        with pytest.raises(BusTimeout):
            put(records, item=b"never")
    assert values(records, "item") == [b"stored"]


def test_steps_hold_on_a_stream_of_three_replicas(tmp_path: Path) -> None:
    with cluster(tmp_path) as urls:
        buses = [open_bus(BusConfig(backend="nats", url=url)) for url in urls]
        try:
            Records(buses[0], "inbox-proof").provision(replicas=3)

            def add(bus: Any) -> None:
                mine = Records(bus, "inbox-proof")

                def body(step: Step) -> None:
                    step.get("fence")
                    step.put("count", str(int(step.get("count") or b"0") + 1).encode())

                done = 0
                while done < 20:
                    try:
                        mine.run(body)
                    except StateConflict:
                        continue
                    done += 1

            with ThreadPoolExecutor(3) as pool:
                list(pool.map(add, buses))
            assert Records(buses[1], "inbox-proof").get("count").value == b"60"
        finally:
            for bus in buses:
                bus.close()


def test_a_missing_record_reads_as_revision_zero(records: Records) -> None:
    assert records.get("nothing") == Record(None, 0)
