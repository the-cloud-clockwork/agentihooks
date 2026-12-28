import asyncio
import json
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from nats.errors import TimeoutError as BusTimeout
from nats.js.errors import APIError, NotFoundError, ServiceUnavailableError

from scripts.events import nats_batch
from scripts.events.bus import StateConflict, StateRefused
from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox import store_calls
from scripts.inbox.record_client import ON_RECORDS, StoreClient
from scripts.inbox.record_layout import INLINE_ITEMS
from scripts.inbox.record_store import Answering
from scripts.inbox.records import (
    ANSWERS,
    GATE,
    NAMED,
    ROOM,
    TOGETHER,
    WRITTEN,
    Record,
    Records,
    Step,
    Write,
    key_of,
    parts_of,
)
from tests.events.nats_server import cluster, running

pytestmark = pytest.mark.xdist_group("nats-inbox")
lets_4_mib_wait = pytest.mark.parametrize("url", [{"max_pending": 4 << 20}], indirect=True, ids=["4-mib"])


@pytest.fixture
def url(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[str]:
    with running(tmp_path / "nats", **getattr(request, "param", {})) as found:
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


@pytest.mark.feature("ci-nats-test-stores")
def test_the_server_of_a_test_is_not_on_the_disk_unless_the_test_asks(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    asked = list[bool]()

    @contextmanager
    def started(store: Path, on_disk: bool = False) -> Iterator[str]:
        asked.append(on_disk)
        yield str(store)

    monkeypatch.setitem(globals(), "running", started)
    assert request.getfixturevalue("url").endswith("nats")
    assert asked == [False]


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


@pytest.mark.feature("record-list-copies")
def test_only_the_records_written_since_are_sent_and_the_dropped_ones_named(records: Records) -> None:
    def write(step: Step) -> None:
        for name in ("parts.a", "parts.b", "parts.c"):
            step.put(name, b"first")

    def drop(step: Step) -> None:
        step.put("parts.a", b"changed")
        step.drop("parts.b")

    records.run(write)
    first = records.get("parts.c").revision
    records.run(drop)
    last = max(records.get(name).revision for name in ("parts.a", "parts.b"))
    found = records.since("parts", first, last)
    assert found is not None
    assert {name: record.value for name, record in found.items()} == {"parts.a": b"changed", "parts.b": None}
    assert records.since("parts", last, last) == {}
    assert records.since("parts", first, last + 1) is None
    assert records.since("nothing", first, last) is None


def test_the_clock_of_a_store_the_server_does_not_hold_raises_the_servers_error(bus: Any) -> None:
    with pytest.raises(NotFoundError, match="stream not found"):
        Records(bus, "inbox-absent").now_ms()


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


@pytest.mark.feature("swarm-record-store")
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


def test_many_records_come_in_answers_of_any_server_unless_it_lags(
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
    found = records.many(["missing", *names])
    assert single == []
    assert {name: held.value for name, held in found.items() if held.value is not None} == {
        name: name.encode() for name in names if name != "r7"
    }
    assert found["r7"].revision > 0 and found["missing"] == Record(None, 0)

    async def ahead() -> int:
        return 10**9

    monkeypatch.setattr(records, "_newest", ahead)
    assert records.many(names) == {name: found[name] for name in names} and single == names


@pytest.mark.feature("swarm-record-store")
def test_a_page_a_server_answered_from_behind_its_leader_is_asked_for_again_and_no_key_by_itself(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [f"r{number}" for number in range(1100)]
    records.load({name: Write(name.encode()) for name in names})
    together, from_leader = records._together, records._from_leader
    late, single = set[str](), list[str]()

    async def behind_once(subjects: list[str]) -> tuple[dict[str, nats_batch.Last], int, int]:
        found, upto, left = await together(subjects)
        if subjects[0] in late:
            return found, upto, left
        late.add(subjects[0])
        return {}, upto - 1, left

    async def noted(keys: list[str]) -> list[Any]:
        single.extend(keys)
        return await from_leader(keys)

    monkeypatch.setattr(records, "_together", behind_once)
    monkeypatch.setattr(records, "_from_leader", noted)
    found = records.many(names)
    assert {name: held.value for name, held in found.items()} == {name: name.encode() for name in names}
    assert (len(late), single) == (-(-len(names) // NAMED), [])
    late.clear()
    assert records.at_once(names[:2])[1]


@pytest.mark.feature("swarm-record-store")
def test_a_server_behind_is_not_taken_for_the_leader_while_the_stream_has_none(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(records, a=b"1", b=b"2")
    request, asked = records.bus._nc.request, list[str]()

    async def electing(subject: str, *rest: Any, **named: Any) -> Any:
        answer = await request(subject, *rest, **named)
        if ".STREAM.INFO." not in subject or asked:
            return answer
        asked.append(subject)
        info = json.loads(answer.data)
        del info["cluster"]["leader"]
        info["state"]["last_seq"] = 1
        return SimpleNamespace(data=json.dumps(info).encode())

    async def behind(subjects: list[str]) -> tuple[dict[str, nats_batch.Last], int, int]:
        return {}, 1, 0

    monkeypatch.setattr(records.bus._nc, "request", electing)
    monkeypatch.setattr(records, "_together", behind)
    assert [held.value for held in records.many(["a", "b"]).values()] == [b"1", b"2"]
    assert len(asked) == 1


@pytest.mark.feature("swarm-record-store")
def test_a_slow_server_that_stays_behind_leaves_a_read_time_to_ask_the_leader(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(records, a=b"1", b=b"2")
    together, asked = records._together, list[int]()

    async def slow_and_behind(subjects: list[str]) -> tuple[dict[str, nats_batch.Last], int, int]:
        _, upto, left = await together(subjects)
        asked.append(upto)
        await asyncio.sleep(0.2)
        return {}, upto - 1, left

    monkeypatch.setattr(records, "_together", slow_and_behind)
    assert [held.value for held in records.many(["a", "b"]).values()] == [b"1", b"2"]
    assert len(asked) <= 3


@pytest.mark.feature("swarm-record-store")
def test_records_that_one_answer_has_no_room_for_are_read_too(records: Records) -> None:
    """The server ends an answer early, once it holds the 8 MiB asked for, and only says how many are left."""
    names = [key_of("large", str(number)) for number in range(15)]
    records.load({name: Write(name.encode().ljust(700_000, b".")) for name in names})
    found, one = records.at_once([*names, "missing"])
    assert [held.value and held.value.rstrip(b".") for held in found.values()] == [*map(str.encode, names), None]
    assert not one
    records.load({key_of("fewer", str(number)): Write(b"." * 700_000) for number in range(15)})
    assert len(records.under("fewer")) == 15


@pytest.mark.feature("swarm-record-store")
@lets_4_mib_wait
def test_more_records_than_the_server_lets_wait_are_read(records: Records) -> None:
    """The server closes the connection of a reader for which more than its limit waits, here 4 MiB."""
    names = [key_of("many", str(number)) for number in range(15_000)]
    records.load(dict.fromkeys(names, Write(b"." * 1000)))
    assert records.under("many").keys() == {*names} and records.bus._nc.stats["reconnects"] == 0


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("lost", [1, 3])
def test_an_answer_that_lost_a_message_fails(records: Records, monkeypatch: pytest.MonkeyPatch, lost: int) -> None:
    put(records, a=b"1", b=b"2", c=b"3")
    nc = records.bus._nc
    subscribe = nc.subscribe

    async def losing(*args: Any, **kwargs: Any) -> Any:
        found = await subscribe(*args, **kwargs)
        next_msg, taken = found.next_msg, list[int]()

        async def after(timeout: float) -> Any:
            taken.append(1)
            if len(taken) == lost:
                await next_msg(timeout=timeout)
            return await next_msg(timeout=timeout)

        monkeypatch.setattr(found, "next_msg", after)
        return found

    monkeypatch.setattr(nc, "subscribe", losing)
    with pytest.raises(BusTimeout):
        records.many(["a", "b", "c"])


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


@pytest.mark.feature("swarm-record-store")
def test_a_claim_whose_answer_was_lost_is_told_as_stored_though_the_next_claimer_replaced_its_first_record(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(records, waiting=b"1,2")
    publish = records._publish

    async def replaced(messages: Any, name: str) -> None:
        await publish(messages, name)
        await records.bus._nc.request(f"{records._prefix}waiting", b"", timeout=5)
        raise BusTimeout

    with monkeypatch.context() as patch:
        patch.setattr(records, "_publish", replaced)
        put(records, waiting=b"2", item=b"claimed")
    assert values(records, "waiting", "item") == [b"", b"claimed"]


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("sent", [True, False])
def test_a_claim_the_server_had_not_reached_when_its_answer_was_lost_is_told_as_it_ends(
    records: Records, monkeypatch: pytest.MonkeyPatch, sent: bool
) -> None:
    nc = records.bus._nc
    request = nc.request

    async def behind_others(
        subject: str, data: bytes = b"", timeout: float = 5, headers: dict[str, str] | None = None
    ) -> Any:
        if "Nats-Batch-Commit" not in (headers or {}):
            return await request(subject, data, timeout=timeout, headers=headers)
        for number in range(2000):
            ahead = {"Nats-Batch-Id": f"ahead-{number}", "Nats-Batch-Sequence": "1", "Nats-Batch-Commit": "1"}
            await nc.publish(f"{records._prefix}ahead", b"", headers=ahead)
        if not sent:
            raise BusTimeout
        return await request(subject, data, timeout=0.01, headers=headers)

    with monkeypatch.context() as patch:
        patch.setattr(nc, "request", behind_others)
        if sent:
            put(records, waiting=b"2", item=b"claimed")
        else:
            with pytest.raises(BusTimeout):
                put(records, waiting=b"2", item=b"claimed")
    assert values(records, "item") == [b"claimed" if sent else None]


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("stored", [True, False])
def test_a_refusal_of_another_thread_does_not_hide_a_step_that_was_stored(
    records: Records, monkeypatch: pytest.MonkeyPatch, stored: bool
) -> None:
    publish = records._publish

    async def lost(messages: Any, name: str) -> None:
        if stored:
            await publish(messages, name)
        refusal = f'permissions violation for publish to "$kv.{records.bucket}.other"'
        records.bus._refusals._seen.append((time.monotonic(), refusal))
        raise BusTimeout

    with monkeypatch.context() as patch:
        patch.setattr(records, "_publish", lost)
        if stored:
            put(records, item=b"stored")
        else:
            with pytest.raises(StateRefused, match="other"):
                put(records, item=b"never")
    assert values(records, "item") == [b"stored" if stored else None]


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize(("read", "at_once"), [("many", ROOM), ("at_once", ANSWERS)], ids=["pages", "wide answers"])
def test_two_large_reads_share_the_answers_that_run_at_once(
    records: Records, monkeypatch: pytest.MonkeyPatch, read: str, at_once: int
) -> None:
    names = [key_of("row", str(number)) for number in range(3000)]
    records.load(dict.fromkeys(names, Write(b"x")))
    answer, running_now, most = records._answer, [0], [0]

    async def counted(subjects: list[str]) -> Any:
        running_now[0] += 1
        most[0] = max(most[0], running_now[0])
        try:
            return await answer(subjects)
        finally:
            running_now[0] -= 1

    monkeypatch.setattr(records, "_answer", counted)
    with ThreadPoolExecutor(3) as pool:
        for found in pool.map(getattr(records, read), [names] * 3):
            held: dict[str, Record] = found if read == "many" else found[0]
            assert all(one.value == b"x" for one in held.values())
    assert most == [at_once]


@pytest.mark.feature("long-record-read-lets-others-in")
def test_a_read_that_comes_during_a_long_one_is_sent_after_few_of_its_pages(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [key_of("row", str(number)) for number in range(3000)]
    records.load(dict.fromkeys(names, Write(b"x")))
    answer, sent, begun = records._answer, list[int](), asyncio.Event()

    async def noted(subjects: list[str]) -> Any:
        sent.append(len(subjects))
        begun.set()
        return await answer(subjects)

    monkeypatch.setattr(records, "_answer", noted)
    claim = names[: 2 * NAMED]

    async def a_claim_during_a_sweep() -> tuple[int, list[Any], list[Any]]:
        sweep = asyncio.ensure_future(records._last_all(names))
        await begun.wait()
        before = len(sent)
        found, _ = await records._last_all(claim, TOGETHER)
        return before, found, (await sweep)[0]

    before, claimed, swept = records._run(a_claim_during_a_sweep())
    assert [last.data for last in claimed] == [b"x"] * len(claim)
    assert [last.data for last in swept] == [b"x"] * len(names)
    at = sent.index(len(claim) + 1)
    assert at - before <= ROOM < len(sent) - at


@pytest.mark.feature("swarm-record-store")
def test_a_connection_reads_one_large_listing_at_a_time_whatever_the_bucket(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = Records(records.bus, "another-bucket")
    other.provision()
    for held in (records, other):
        monkeypatch.setattr(held, "_direct", False)
    rows = {key_of("row", str(number)): Write(b"x") for number in range(3000)}
    records.load(rows)
    other.load(rows)
    consumer, open_now, most = nats_batch._consumer, [0], [0]

    async def counted(*args: Any) -> Any:
        found = await consumer(*args)
        unsubscribe = found[0].unsubscribe
        open_now[0] += 1
        most[0] = max(most[0], open_now[0])

        async def ended(*args: Any) -> None:
            open_now[0] -= 1
            await unsubscribe(*args)

        monkeypatch.setattr(found[0], "unsubscribe", ended)
        return found

    monkeypatch.setattr(nats_batch, "_consumer", counted)
    reads: list[Callable[[str], Mapping[str, Any]]] = [records.notes, other.notes, records.under, other.under]
    with ThreadPoolExecutor(4) as pool:
        listed = [pool.submit(read, "row") for read in reads * 3]
        assert all(len(found.result()) == 3000 for found in listed)
    assert (most, open_now) == ([1], [0])


@pytest.mark.feature("swarm-record-store")
def test_a_listing_a_server_answered_from_behind_its_leader_is_asked_for_again_without_a_consumer(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = {key_of("row", str(number)): Write(b"x") for number in range(3)}
    records.load(rows)
    together, consumer = records._together, nats_batch._consumer
    answers, consumers = list[int](), list[list[str]]()

    async def behind_once(subjects: list[str]) -> tuple[dict[str, nats_batch.Last], int, int]:
        found, upto, left = await together(subjects)
        answers.append(upto)
        return (found, upto, left) if len(answers) > 1 else ({}, upto - 1, left)

    async def counted(js: Any, stream: str, group: list[str], *args: Any) -> Any:
        consumers.append(group)
        return await consumer(js, stream, group, *args)

    monkeypatch.setattr(records, "_together", behind_once)
    monkeypatch.setattr(nats_batch, "_consumer", counted)
    assert records.under("row").keys() == rows.keys()
    assert (len(answers), consumers) == (2, [])


@pytest.mark.feature("swarm-record-store")
def test_a_login_that_may_ask_for_direct_answers_opens_no_consumer_for_a_long_record(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One answer holds 1,024 records. A consumer with two filters makes the server search the rest of the stream while
    every other read of it waits."""
    names = [key_of("row", f"{number:04}") for number in range(1100)]
    rows = {name: Write(b"x", notes={WRITTEN: "7"}) for name in names}
    records.load(rows)
    put(records, head=b"row")
    head = records.get("head").revision
    consumer, consumers = nats_batch._consumer, list[list[str]]()

    async def counted(js: Any, stream: str, group: list[str], *args: Any) -> Any:
        consumers.append(group)
        return await consumer(js, stream, group, *args)

    monkeypatch.setattr(nats_batch, "_consumer", counted)
    assert records.below("row", "head", head).keys() == rows.keys()
    assert records.notes("row").keys() == rows.keys()
    assert records.written(names[:30]) == dict.fromkeys(names[:30], 7)
    assert consumers == []


@pytest.mark.feature("swarm-record-store")
def test_a_login_without_direct_answers_dates_the_held_records_through_one_consumer(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept, dropped, never = (key_of("row", name) for name in ("kept", "dropped", "never"))
    records.load({name: Write(b"x", notes={WRITTEN: "7"}) for name in (kept, dropped)})
    monkeypatch.setattr(records, "_direct", False)
    records.run(lambda step: step.drop(dropped))
    consumer, consumers = nats_batch._consumer, list[list[str]]()

    async def counted(js: Any, stream: str, group: list[str], *args: Any) -> Any:
        consumers.append(group)
        return await consumer(js, stream, group, *args)

    monkeypatch.setattr(nats_batch, "_consumer", counted)
    assert records.written([kept, dropped, never]) == {kept: 7}
    assert len(consumers) == 1


@pytest.mark.feature("swarm-record-store")
def test_a_listing_ends_when_a_record_it_counted_ends_its_life_before_it_was_sent(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server sends about 2 MiB ahead of the reader and holds the rest back, the short lived record among them."""
    rows = {key_of("row", str(number)): Write(b"." * 900_000) for number in range(5)}
    records.load(rows)
    records.load({key_of("row", "short"): Write(b"x", life_s=2)})
    js, stream = records.bus._js, "KV_inbox-proof"
    consumer, counted = nats_batch._consumer, list[int]()

    async def outlived(*args: Any) -> Any:
        sub, info = await consumer(*args)
        counted.append(info["num_pending"] + info["delivered"]["consumer_seq"])
        while True:
            try:
                await js.get_msg(stream, subject=f"$KV.inbox-proof.{key_of('row', 'short')}")
            except NotFoundError:
                return sub, info
            await asyncio.sleep(0.05)

    monkeypatch.setattr(nats_batch, "_consumer", outlived)
    monkeypatch.setattr(records, "_direct", False)
    assert records.under("row").keys() == rows.keys()
    assert counted == [6]


@pytest.mark.feature("swarm-record-store")
def test_the_first_key_that_cannot_be_read_ends_the_reads_of_the_others(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    async def unanswered(stream: str, subject: str) -> None:
        asked.append(subject)
        if len(asked) == 1:
            raise ServiceUnavailableError
        await asyncio.sleep(0.01)

    monkeypatch.setattr(records, "_direct", False)
    monkeypatch.setattr(records.bus._js, "get_msg", unanswered)
    with pytest.raises(ServiceUnavailableError):
        records.many([f"key-{number}" for number in range(200)])
    time.sleep(0.5)
    assert nats_batch.READERS <= len(asked) < 2 * nats_batch.READERS


@pytest.mark.feature("swarm-record-store")
def test_a_name_that_goes_between_two_pages_hides_no_other(records: Records, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server lists 100,000 names a page and counts the next page's begin on the list as it is then."""
    names = [key_of("row", f"{number:04}") for number in range(4000)]
    held = {*names[1:]}

    async def listed(subject: str, payload: bytes, timeout: float) -> Any:
        begin = json.loads(payload)["offset"]
        found = {f"$KV.inbox-proof.{name}": 1 for name in names[begin : begin + 1500]}
        page = {"total": len(names), "state": {"subjects": found}, "cluster": {"leader": "lead"}}
        answer = json.dumps(page).encode()
        if begin == 0:
            names.pop(0)
        return SimpleNamespace(data=answer)

    monkeypatch.setattr(records.bus._nc, "request", listed)
    found = records.names()
    assert held <= {*found} and len(found) == len({*found}) == 4000


def test_steps_hold_on_a_stream_of_three_replicas(tmp_path: Path) -> None:
    with cluster(tmp_path) as urls:
        buses = [open_bus(BusConfig(backend="nats", url=url)) for url in urls]
        try:
            Records(buses[0], "inbox-proof").provision(replicas=3)

            def add(bus: Any) -> None:
                mine = Records(bus, "inbox-proof")

                done = 0

                def body(step: Step) -> None:
                    if done % 2:
                        step.get("fence")
                    step.put("count", str(int(step.get("count") or b"0") + 1).encode())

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


@pytest.mark.feature("record-batch-waits-once")
@pytest.mark.parametrize("lost", [False, True], ids=["whole", "without-its-first-message"])
def test_a_batch_waits_for_its_commit_and_is_sent_again_when_the_server_missed_its_start(
    records: Records, monkeypatch: pytest.MonkeyPatch, lost: bool
) -> None:
    nc = records.bus._nc
    publish, dropped = nc.publish, list[str]()

    async def losing(subject: str, data: bytes = b"", **kwargs: Any) -> None:
        if lost and not dropped and (kwargs.get("headers") or {}).get("Nats-Batch-Sequence") == "1":
            dropped.append(subject)
            return
        await publish(subject, data, **kwargs)

    monkeypatch.setattr(nc, "publish", losing)
    asked = store_calls.Count()
    with store_calls.into(asked):
        put(records, one=b"1", two=b"2", three=b"3")
    assert values(records, "one", "two", "three") == [b"1", b"2", b"3"]
    assert len(dropped) == lost
    waits = {part: calls for part, (_, calls) in asked.parts.items() if part != "last sequence"}
    assert waits == ({"commit": 2, "first answer": 1} if lost else {"commit": 1})


@pytest.mark.feature("record-batch-waits-once")
def test_a_step_of_one_record_is_stored_without_a_batch_and_one_of_two_as_a_batch(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    nc = records.bus._nc
    request, batches = nc.request, list[bool]()

    async def noted(subject: str, data: bytes = b"", **kwargs: Any) -> Any:
        if subject.startswith(records._prefix):
            batches.append("Nats-Batch-Id" in (kwargs.get("headers") or {}))
        return await request(subject, data, **kwargs)

    monkeypatch.setattr(nc, "request", noted)
    put(records, alone=b"1")
    records.run(lambda step: step.drop("alone"))
    put(records, one=b"1", two=b"2")
    assert batches == [False, False, True]
    assert values(records, "alone", "one", "two") == [None, b"1", b"2"]


@pytest.mark.feature("record-batch-waits-once")
@pytest.mark.parametrize("held", [None, b"before"], ids=["missing", "held"])
def test_a_step_of_one_record_another_writer_changed_stores_nothing(records: Records, held: bytes | None) -> None:
    if held is not None:
        put(records, item=held)
    step = Step(records)
    step.put("item", b"late")
    put(records, item=b"first")
    with pytest.raises(StateConflict):
        records.commit(step)
    assert values(records, "item") == [b"first"]


@pytest.mark.feature("record-batch-waits-once")
def test_a_batch_under_way_is_refused_once_a_step_of_one_record_wrote_the_same_record(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    nc = records.bus._nc
    request = nc.request

    async def overtaken(subject: str, data: bytes = b"", **kwargs: Any) -> Any:
        if "Nats-Batch-Commit" in (kwargs.get("headers") or {}):
            await asyncio.to_thread(put, records, item=b"alone")
        return await request(subject, data, **kwargs)

    put(records, item=b"before")
    step = Step(records)
    step.put("item", b"batch")
    step.put("other", b"batch")
    monkeypatch.setattr(nc, "request", overtaken)
    with pytest.raises(StateConflict):
        records.commit(step)
    assert values(records, "item", "other") == [b"alone", None]


@pytest.mark.feature("record-batch-waits-once")
def test_a_batch_the_server_keeps_refusing_raises_its_refusal_and_stores_nothing(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    nc = records.bus._nc
    publish = nc.publish

    async def losing(subject: str, data: bytes = b"", **kwargs: Any) -> None:
        if (kwargs.get("headers") or {}).get("Nats-Batch-Sequence") != "2":
            await publish(subject, data, **kwargs)

    monkeypatch.setattr(nc, "publish", losing)
    with pytest.raises(APIError, match="incomplete"):
        put(records, one=b"1", two=b"2", three=b"3")
    assert values(records, "one", "two", "three") == [None, None, None]


def test_a_missing_record_reads_as_revision_zero(records: Records) -> None:
    assert records.get("nothing") == Record(None, 0)


@pytest.mark.feature("swarm-launch-bounded-reads")
def test_hash_pages_read_the_first_bounded_table_batch_among_foreign_records(bus: Any) -> None:
    records = Answering(bus, "inbox-proof")
    records.provision()
    put(records, **{GATE: ON_RECORDS.encode()})
    client = StoreClient(lambda: records)
    for begin in range(0, 12000, 500):
        with client.pipeline() as pipe:
            for number in range(begin, begin + 500):
                pipe.set(f"foreign-{number}", "x")
            pipe.execute()
    expected = {f"task-{number}": f"report-{number}" for number in range(INLINE_ITEMS + 1)}
    client.hset("reports", mapping=expected)
    cursor, page = client.hash_page("reports", count=3)
    assert cursor
    assert len(page) == 3
    assert page.items() <= expected.items()
