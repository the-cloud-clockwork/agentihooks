import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import fakeredis
import pytest
from redis.exceptions import RedisError

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox import record_client, records_move
from scripts.inbox.record_client import HELD, ON_RECORDS, ON_REDIS, SWITCH, RoutedRedis
from scripts.inbox.records import Records
from scripts.inbox.store import CLOSED_LIFE_S, InboxError, InboxStore
from tests.events.nats_server import running

pytestmark = pytest.mark.xdist_group("nats-inbox")


@pytest.fixture
def records(tmp_path: Path) -> Iterator[Records]:
    with running(tmp_path / "nats") as url:
        bus = open_bus(BusConfig(backend="nats", url=url))
        found = Records(bus, "inbox-proof")
        found.provision()
        yield found
        bus.close()


@pytest.fixture
def redis() -> Any:
    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


def inbox(redis: Any, records: Records) -> InboxStore:
    """The inbox as one process opens it: its own client over the same two stores."""
    server = redis.connection_pool.connection_kwargs["server"]
    return InboxStore(RoutedRedis(fakeredis.FakeRedis(server=server, decode_responses=True), lambda: records))


def held(redis: Any) -> dict[str, Any]:
    return records_move.from_redis(redis, records_move.redis_names(redis))


def test_the_inbox_moves_to_nats_and_back_with_every_message_and_step(redis: Any, records: Records) -> None:
    before = inbox(redis, records)
    waiting = before.send("alice", "bob", "one", ref="r1")
    closed = before.send("alice", "bob", "two")
    before.close(closed.id, "bob", "done", "it is merged")
    before.seats.occupy("eng-1@sw", "carol", 1)
    kept = held(redis)

    assert records_move.move(redis, records, ON_RECORDS) == len(kept)
    after = inbox(redis, records)
    assert [item.id for item in after.open_items("bob")] == [waiting.id]
    assert after.history(closed.id) == before.history(closed.id)
    assert after.seats.occupant("eng-1@sw").occupant == "carol"
    assert held(redis) == kept
    late = after.send("alice", "bob", "three")
    after.close(waiting.id, "bob", "done", "it is merged")
    assert held(redis) == kept

    records_move.move(redis, records, ON_REDIS)
    plain = InboxStore(redis)
    assert [item.id for item in plain.open_items("bob")] == [late.id]
    assert plain.get(waiting.id).state == plain.get(closed.id).state == "done"
    assert 0 < redis.ttl(plain.key("item", closed.id)) <= CLOSED_LIFE_S
    assert [step["state"] for step in plain.history(waiting.id)] == ["pending", "done"]


def test_a_process_that_started_before_the_move_writes_only_where_the_inbox_is(redis: Any, records: Records) -> None:
    old = inbox(redis, records)
    first = old.send("alice", "bob", "one")
    records_move.move(redis, records, ON_RECORDS)
    kept = held(redis)
    second = old.send("alice", "bob", "two")
    old.close(first.id, "bob", "done", "it is merged")
    assert held(redis) == kept
    assert [item.id for item in inbox(redis, records).open_items("bob")] == [second.id]
    records_move.move(redis, records, ON_REDIS)
    third = old.send("alice", "bob", "three")
    assert [item.id for item in InboxStore(redis).open_items("bob")] == [second.id, third.id]


def test_a_write_begun_before_the_hold_is_refused_and_not_lost(redis: Any, records: Records) -> None:
    before = inbox(redis, records)
    item = before.send("alice", "bob", "one")
    with before.redis.pipeline() as pipe:
        pipe.watch(before.key("item", item.id))
        records_move.move(redis, records, ON_RECORDS)
        pipe.multi()
        pipe.hset(before.key("item", item.id), "state", "read")
        with pytest.raises(RedisError):
            pipe.execute()
    assert redis.hget(before.key("item", item.id), "state") == "pending"
    assert before.get(item.id).state == "pending"


def test_writes_while_the_inbox_moves_wait_and_land_once(
    redis: Any, records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(record_client, "HELD_PAUSE_S", 0.01)
    senders = [inbox(redis, records) for _ in range(3)]
    sent: list[str] = []
    stop = threading.Event()

    def keep_sending(store: InboxStore) -> None:
        while not stop.is_set():
            sent.append(store.send("alice", "bob", "again").id)

    threads = [threading.Thread(target=keep_sending, args=(store,)) for store in senders]
    for thread in threads:
        thread.start()
    try:
        for target in (ON_RECORDS, ON_REDIS, ON_RECORDS):
            records_move.move(redis, records, target)
    finally:
        stop.set()
        for thread in threads:
            thread.join()
    listed = [item.id for item in inbox(redis, records).inbox("bob")]
    assert sorted(listed) == sorted(sent)
    assert len(listed) == len(set(listed)) > 3


def test_a_held_inbox_refuses_a_write_after_its_wait(
    redis: Any, records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(record_client, "HELD_S", 0.0)
    redis.set(SWITCH, HELD)
    with pytest.raises(RedisError):
        inbox(redis, records).send("alice", "bob", "one")
    assert held(redis) == {}


def test_a_move_that_fails_leaves_the_inbox_where_it_was(
    redis: Any, records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = inbox(redis, records)
    item = store.send("alice", "bob", "one")

    def fail(*_: object) -> int:
        raise records_move.MoveError("no")

    with monkeypatch.context() as patch:
        patch.setattr(records_move, "copy_to_records", fail)
        with pytest.raises(records_move.MoveError):
            records_move.move(redis, records, ON_RECORDS)
    store.close(item.id, "bob", "done", "it is merged")
    assert InboxStore(redis).get(item.id).state == "done"
    with pytest.raises(records_move.MoveError):
        records_move.move(redis, records, ON_REDIS)


def test_a_second_move_replaces_what_an_earlier_one_left(redis: Any, records: Records) -> None:
    store = inbox(redis, records)
    item = store.send("alice", "bob", "one")
    records_move.move(redis, records, ON_RECORDS)
    records_move.move(redis, records, ON_REDIS)
    store.close(item.id, "bob", "done", "it is merged")
    records_move.move(redis, records, ON_RECORDS)
    assert inbox(redis, records).get(item.id).state == "done"
    with pytest.raises(InboxError):
        inbox(redis, records).close(item.id, "bob", "done", "again")
