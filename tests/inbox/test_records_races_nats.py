"""The record store while something else writes, sweeps, moves the keys, lags or drops the connection."""

import asyncio
import json
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from nats.errors import NoServersError
from nats.errors import TimeoutError as BusTimeout

from scripts.events import nats_batch
from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.events.nats_payload import KV_HEADER_BUDGET
from scripts.inbox import record_client, record_store, record_sweep
from scripts.inbox import records as records_module
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient, step
from scripts.inbox.record_layout import head_of
from scripts.inbox.record_store import Answering, Commands
from scripts.inbox.records import STEP, STEPS_KEPT, Record
from scripts.storage.errors import StoreError, StoreGone, StoreSilent
from tests.events.nats_server import running

pytestmark = pytest.mark.xdist_group("nats-inbox")


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("races") / "nats") as found:
        yield found


@pytest.fixture
def records(url: str, request: pytest.FixtureRequest) -> Iterator[Answering]:
    bus = open_bus(BusConfig(backend="nats", url=url))
    found = Answering(bus, f"swarm-{abs(hash(request.node.name))}")
    found.provision()
    yield found
    bus.close()


def gate(records: Answering, side: str) -> None:
    records.run(lambda step: step.put(GATE, side.encode()))


@pytest.fixture
def client(records: Answering) -> StoreClient:
    gate(records, ON_RECORDS)
    return StoreClient(lambda: records)


class Quiet:
    """A Redis on which nothing rings."""

    def pubsub(self) -> "Quiet":
        return self

    def get_message(self, ignore_subscribe_messages: bool, timeout: float) -> None:
        return None


def both(client: StoreClient, value: str) -> None:
    with client.pipeline() as pipe:
        pipe.set("a", value)
        pipe.set("b", value)
        pipe.execute()


@pytest.mark.feature("swarm-record-store")
def test_a_step_that_failed_on_values_read_at_two_moments_runs_again(client: StoreClient) -> None:
    both(client, "1")
    written: list[str] = []

    def body(redis: Commands) -> str:
        one = redis.get("a")
        if not written:
            written.append("2")
            both(client, "2")
        if one != redis.get("b"):
            raise StoreError("already claimed")
        return one

    assert step(client, body) == "2"


@pytest.mark.feature("swarm-record-store")
def test_a_step_that_failed_on_values_that_still_stand_raises(client: StoreClient) -> None:
    def body(redis: Commands) -> None:
        raise StoreError(f"already claimed by {redis.get('a')}")

    both(client, "1")
    with pytest.raises(StoreError, match="claimed by 1"):
        step(client, body)


@pytest.mark.feature("swarm-record-store")
def test_one_read_of_several_keys_shows_one_moment(
    client: StoreClient, records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    both(client, "1")
    from_leader = records._from_leader
    torn: list[int] = []

    async def lagging(subjects: list[str]) -> tuple[dict[str, Any], int, int]:
        return {}, -1, 0

    async def between(keys: list[str]) -> list[Any]:
        if len(keys) != 2 or torn:
            return await from_leader(keys)
        torn.append(1)
        first = await from_leader(keys[:1])
        await asyncio.to_thread(both, client, "2")
        return first + await from_leader(keys[1:])

    monkeypatch.setattr(records, "_together", lagging)
    monkeypatch.setattr(records, "_from_leader", between)
    assert client.mget("a", "b") == ["2", "2"] and torn


@pytest.mark.feature("swarm-record-store")
def test_keys_that_came_in_one_answer_are_not_asked_for_again(
    client: StoreClient, records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    both(client, "1")
    at_once = records.at_once
    asked: list[int] = []

    def noted(keys: list[str]) -> tuple[dict[str, Record], bool]:
        found, one = at_once(keys)
        if len(keys) > 1:
            assert one
            asked.append(len(keys))
        return found, one

    monkeypatch.setattr(records, "at_once", noted)
    assert client.mget("a", "b") == ["1", "1"] and client.mget("c", "d", "e") == [None] * 3
    assert asked == [2, 3]


def lose_the_answer(
    records: Answering, monkeypatch: pytest.MonkeyPatch, stored: bool, change: Callable[[], object]
) -> None:
    """Lose the answer to each commit of records after change was made: once the server stored the commit or, without
    stored, before it was sent."""
    publish = records._publish

    async def lost(messages: Any, name: str) -> None:
        if stored:
            await publish(messages, name)
        await asyncio.to_thread(change)
        raise BusTimeout

    monkeypatch.setattr(records, "_publish", lost)


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("held", [3, 500], ids=["small", "split"])
def test_a_claim_of_one_field_is_told_as_stored_though_others_changed_the_shared_hash(
    client: StoreClient, records: Answering, monkeypatch: pytest.MonkeyPatch, held: int
) -> None:
    client.hset("claims", mapping={f"task-{number}": "1" for number in range(held)})
    other = StoreClient(lambda: Answering(records.bus, records.bucket))

    def change() -> None:
        for number in range(4):
            other.hset("claims", f"later-{number}", "1")

    lose_the_answer(records, monkeypatch, True, change)
    assert client.hsetnx("claims", "mine", "1") == 1
    assert other.hsetnx("claims", "mine", "1") == 0


@pytest.mark.feature("swarm-record-store")
def test_a_claim_that_was_never_stored_is_told_as_failed_though_another_wrote_the_same_value(
    client: StoreClient, records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.hset("claims", "task", "1")
    other = StoreClient(lambda: Answering(records.bus, records.bucket))
    lose_the_answer(records, monkeypatch, False, lambda: other.hsetnx("claims", "mine", "1"))
    with pytest.raises(StoreSilent):
        client.hsetnx("claims", "mine", "1")
    assert other.hget("claims", "mine") == "1"


@pytest.mark.feature("swarm-record-store")
def test_the_steps_a_key_names_stay_few_and_leave_room_in_its_headers(client: StoreClient, records: Answering) -> None:
    for number in range(STEPS_KEPT + 4):
        client.hset("claims", "task", str(number))
    [last], _ = records._run(records._last_all([head_of("claims")]))
    assert len(last.headers[STEP].split()) == STEPS_KEPT
    assert sum(len(f"{name}: {value}\r\n") for name, value in last.headers.items()) < KV_HEADER_BUDGET


@pytest.fixture
def listing(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[Any], Awaitable[object]]], None]:
    """Has a listing sent only a second after it was asked for, and runs something in that second."""
    body, consumer = nats_batch._body, nats_batch._consumer

    def paused(*args: Any) -> bytes:
        asked = json.loads(body(*args))
        asked["config"]["pause_until"] = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
        return json.dumps(asked).encode()

    def meanwhile(act: Callable[[Any], Awaitable[object]]) -> None:
        async def created(*args: Any) -> Any:
            found = await consumer(*args)
            await act(found[0])
            return found

        monkeypatch.setattr(nats_batch, "_body", paused)
        monkeypatch.setattr(nats_batch, "_consumer", created)

    return meanwhile


@pytest.mark.feature("swarm-record-store")
def test_a_listing_names_every_key_that_is_written_again_before_it_was_sent(
    client: StoreClient,
    records: Answering,
    listing: Callable[[Callable[[Any], Awaitable[object]]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(records, "_direct", False)
    held = [f"k{number}" for number in range(6)]

    def write(names: list[str]) -> None:
        with client.pipeline() as pipe:
            for name in names:
                pipe.set(name, "x")
            pipe.execute()

    write(held)
    listing(lambda _: asyncio.to_thread(write, ["new", *held]))
    assert {*held} <= {*client.scan_iter()}


@pytest.mark.feature("swarm-record-store")
def test_a_listing_that_lost_a_message_fails(
    client: StoreClient,
    records: Answering,
    listing: Callable[[Callable[[Any], Awaitable[object]]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(records, "_direct", False)

    async def lose_one(subscription: Any) -> None:
        heartbeat = True
        while heartbeat:
            heartbeat = "Status" in ((await subscription.next_msg(timeout=5)).headers or {})

    both(client, "1")
    listing(lose_one)
    with pytest.raises(StoreSilent):
        client.scan_iter()


@pytest.mark.parametrize("moment", ["before the check", "after the check"])
@pytest.mark.feature("swarm-record-store")
def test_parts_swept_before_a_step_names_them_are_stored_again(
    client: StoreClient, records: Answering, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    monkeypatch.setattr(records_module, "BATCH_LIMIT", 50)
    monkeypatch.setattr(record_sweep, "PARTS_AT_ONCE", 20)
    monkeypatch.setattr(record_sweep, "UNNAMED_MS", -1)
    firsts: Callable[[Any], dict[str, Record]] = records._firsts
    swept: list[int] = []

    def slept(step: Any) -> dict[str, Record]:
        found = firsts(step) if moment == "after the check" else None
        if not swept:
            swept.append(0)
            pass_ = record_sweep.Sweeper(records).sweep()
            swept[0] = pass_.gone if pass_ else -1
        return firsts(step) if found is None else found

    monkeypatch.setattr(records, "_firsts", slept)
    value = {f"f{number}": f"{number}" for number in range(600)}
    client.hset("big", mapping=value)
    assert swept == [600] and client.hgetall("big") == value


@pytest.mark.parametrize("other_keys", [998, 999])
@pytest.mark.parametrize("moment", ["after the check", "after the batch starts", "before the batch commits"])
@pytest.mark.feature("swarm-record-store")
def test_a_full_step_never_names_parts_swept_after_its_separate_check(
    client: StoreClient, records: Answering, monkeypatch: pytest.MonkeyPatch, other_keys: int, moment: str
) -> None:
    clock = [records.now_ms()]
    monkeypatch.setattr(records, "now_ms", lambda: clock[0])
    verify, request, publish = records.verify, records.bus._nc.request, records.bus._nc.publish
    swept: list[int] = []

    def sweep() -> None:
        swept.append(0)
        clock[0] += record_sweep.UNNAMED_MS + 1
        pass_ = record_sweep.Sweeper(records).sweep()
        swept[0] = pass_.gone if pass_ else -1

    def slept(staged: records_module.Step, keys: list[str]) -> None:
        verify(staged, keys)
        if moment == "after the check" and staged.fresh and not swept:
            sweep()

    async def requested(*args: Any, **kwargs: Any) -> Any:
        answer = await request(*args, **kwargs)
        headers = kwargs.get("headers") or {}
        if (
            moment == "after the batch starts"
            and headers.get("Nats-Batch-Sequence") == "1"
            and STEP in headers
            and not swept
        ):
            await asyncio.to_thread(sweep)
        return answer

    async def published(*args: Any, **kwargs: Any) -> None:
        await publish(*args, **kwargs)
        headers = kwargs.get("headers") or {}
        if moment == "before the batch commits" and headers.get("Nats-Batch-Sequence") == "999" and not swept:
            await asyncio.to_thread(sweep)

    monkeypatch.setattr(records, "verify", slept)
    monkeypatch.setattr(records.bus._nc, "request", requested)
    monkeypatch.setattr(records.bus._nc, "publish", published)
    value = {f"f{number}": str(number) for number in range(600)}
    with client.pipeline() as pipe:
        pipe.hset("big", mapping=value)
        for number in range(other_keys):
            pipe.set(f"plain-{number}", str(number))
        pipe.execute()
    assert swept == [600]
    assert client.hgetall("big") == value
    assert client.mget([f"plain-{number}" for number in range(other_keys)]) == [
        str(number) for number in range(other_keys)
    ]


@pytest.mark.parametrize("writes", [2, 4])
@pytest.mark.feature("swarm-record-store")
def test_a_full_step_retries_competing_writes_or_refuses_at_its_limit(
    client: StoreClient, records: Answering, url: str, monkeypatch: pytest.MonkeyPatch, writes: int
) -> None:
    monkeypatch.setattr(record_store, "TRIES", 4)
    bus = open_bus(BusConfig(backend="nats", url=url))
    other_records = Answering(bus, records.bucket)
    other = StoreClient(lambda: other_records)
    verify = records.verify
    attempts: list[int] = []

    def compete(staged: records_module.Step, keys: list[str]) -> None:
        verify(staged, keys)
        if staged.fresh:
            attempts.append(len(staged.writes))
            if len(attempts) <= writes:
                other.set("competitor", str(len(attempts)))

    monkeypatch.setattr(records, "verify", compete)
    value = {f"f{number}": str(number) for number in range(600)}
    try:
        with client.pipeline() as pipe:
            pipe.hset("big", mapping=value)
            for number in range(999):
                pipe.set(f"plain-{number}", str(number))
            if writes == 4:
                with pytest.raises(StoreGone, match="over 4 tries"):
                    pipe.execute()
                assert not client.exists("big", "plain-0", "plain-998")
            else:
                pipe.execute()
                assert client.hgetall("big") == value
                assert client.get("plain-998") == "998"
        assert attempts == [1000] * min(writes + 1, 4)
        assert other.get("competitor") == str(writes)
    finally:
        bus.close()


@pytest.mark.feature("swarm-record-store")
def test_a_step_whose_parts_were_stored_without_a_sequence_is_refused_before_its_last_batch(
    client: StoreClient, records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(records_module, "BATCH_LIMIT", 50)
    monkeypatch.setattr(record_store, "TRIES", 2)
    client.set("held", "before")
    request = records.bus._nc.request
    named: list[str] = []
    unnumbered: list[str] = []

    async def answered(subject: str, *args: Any, **kwargs: Any) -> Any:
        answer = await request(subject, *args, **kwargs)
        headers = kwargs.get("headers") or {}
        if "Nats-Batch-Id" in headers and STEP in headers:
            named.append(subject)
        elif "Nats-Batch-Commit" in headers:
            stored: dict[str, Any] = json.loads(answer.data)
            del stored["seq"]
            answer.data = json.dumps(stored).encode()
            unnumbered.append(subject)
        return answer

    monkeypatch.setattr(records.bus._nc, "request", answered)
    with pytest.raises(StoreGone, match="over 2 tries"), client.pipeline() as pipe:
        pipe.hset("big", mapping={f"f{number}": str(number) for number in range(600)})
        pipe.set("held", "after")
        pipe.execute()

    assert unnumbered and not named
    assert not client.exists("big") and client.get("held") == "before"


@pytest.mark.feature("swarm-record-store")
def test_a_lagging_server_is_not_believed(
    client: StoreClient, records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = [f"k{number}" for number in range(20)]
    for key in keys:
        client.set(key, "old")
    client.hset("big", mapping={f"f{number}": "old" for number in range(600)})
    together = records._together
    old: dict[str, Any] = {}
    held: list[dict[str, int]] = []

    async def lagging(subjects: list[str], **start: int) -> Any:
        name = f"{' '.join(subjects)} {start}"
        if name in old:
            held.append(start)
        else:
            old[name] = await together(subjects, **start)
        return old[name]

    monkeypatch.setattr(records, "_together", lagging)
    assert set(client.mget(keys)) == {"old"} and set(client.hgetall("big").values()) == {"old"}
    other = StoreClient(lambda: records)
    assert set(other.hgetall("big").values()) == {"old"}
    client.hset("big", mapping={f"f{number}": "between" for number in range(600)})
    assert set(other.hgetall("big").values()) == {"between"}
    with client.pipeline() as pipe:
        for key in keys:
            pipe.set(key, "new")
        pipe.execute()
    client.hset("big", mapping={f"f{number}": "new" for number in range(600)})
    held.clear()
    assert set(client.mget(keys)) == {"new"} and set(client.hgetall("big").values()) == {"new"}
    assert any("seq" in start for start in held)


@pytest.mark.feature("swarm-record-store")
def test_a_corrected_wall_clock_ends_no_lease(
    client: StoreClient, records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.set("lease", "holder", ex=60)
    before, wall = records.now_ms(), time.time
    monkeypatch.setattr(time, "time", lambda: wall() + 3600)
    assert records.now_ms() - before < 30_000 and client.get("lease") == "holder"


@pytest.mark.feature("swarm-record-store")
def test_a_lease_written_after_a_sleep_no_clock_of_the_host_counted_ends_in_the_future(
    client: StoreClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.set("before", "read once")
    boot = records_module.boot_s
    monkeypatch.setattr(records_module, "boot_s", lambda: boot() - 3600)
    client.set("lease", "holder", ex=60)
    assert client.get("lease") == "holder" and time.time() + 30 < client.pexpiretime("lease") / 1000 < time.time() + 90


@pytest.mark.feature("swarm-record-store")
def test_nats_down_at_the_start_is_a_store_error() -> None:
    def down() -> Answering:
        raise NoServersError

    with pytest.raises(StoreGone):
        StoreClient(down).get("a")


@pytest.mark.feature("swarm-record-store")
def test_a_listener_fails_once_the_keys_moved(records: Answering, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(record_client, "MEMO_S", 0.0)
    gate(records, ON_RECORDS)
    client = StoreClient(lambda: records)
    again = client.pubsub()
    again.subscribe("bell")
    client.publish("bell", "eng-1@sw")
    assert [again.get_message(timeout=5)["type"] for _ in range(2)] == ["subscribe", "message"]
    gate(records, "redis")
    with pytest.raises(StoreGone, match="says redis"):
        next(again.listen())
    again.close()


@pytest.mark.feature("swarm-record-store")
def test_a_listener_fails_after_nats_dropped_the_connection(client: StoreClient) -> None:
    listener = client.pubsub()
    listener.subscribe("bell")
    client.publish("bell", "before the cut")
    nc = client.store.records.bus._nc
    client.store.records.bus._loop.run(nc.flush())
    nc.stats["reconnects"] += 1
    assert [listener.get_message(timeout=5)["data"] for _ in range(2)] == [1, "before the cut"]
    with pytest.raises(StoreGone, match="subscribe again"):
        listener.get_message(timeout=0)
    listener.close()
    again = client.pubsub()
    again.subscribe("bell")
    assert again.get_message(timeout=1)["type"] == "subscribe" and again.get_message(timeout=0) is None
    again.close()


@pytest.mark.feature("swarm-record-store")
@pytest.mark.wall_clock
def test_a_long_wait_ends_soon_after_the_connection_was_cut(client: StoreClient) -> None:
    bus = client.store.records.bus
    listener = client.pubsub()
    listener.subscribe("bell")
    assert listener.get_message(timeout=5)["type"] == "subscribe"

    async def cut() -> None:
        bus._nc._transport._io_writer.transport.abort()

    cutter = threading.Timer(1.0, lambda: bus._loop.run(cut()))
    cutter.start()
    begun = time.monotonic()
    with pytest.raises(StoreGone, match="subscribe again"):
        listener.get_message(timeout=45)
    assert 1 <= time.monotonic() - begun < 20
    cutter.join()
    listener.close()


@pytest.mark.feature("swarm-record-store")
@pytest.mark.wall_clock
def test_a_long_wait_ends_soon_after_the_keys_moved(client: StoreClient, records: Answering) -> None:
    listener = client.pubsub()
    listener.subscribe("bell")
    assert listener.get_message(timeout=5)["type"] == "subscribe"
    mover = threading.Timer(1.0, lambda: gate(records, "redis"))
    mover.start()
    begun = time.monotonic()
    with pytest.raises(StoreGone, match="says redis"):
        listener.get_message(timeout=45)
    assert time.monotonic() - begun < 20
    mover.join()
    listener.close()
