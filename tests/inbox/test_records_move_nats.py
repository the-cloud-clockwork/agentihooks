import os
import signal
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.events.record_names import LOGIN_ROOT
from scripts.swarm.keyspace import ROOT
from tests.events.nats_server import running


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("move") / "nats") as found:
        yield found


@pytest.fixture
def records(url: str, tmp_path: Path) -> Iterator[Any]:
    from scripts.inbox.record_store import Answering

    bus = open_bus(BusConfig(backend="nats", url=url))
    found = Answering(bus, f"swarm-{tmp_path.name}", f"logins-{tmp_path.name}")
    found.provision()
    yield found
    bus.close()


@pytest.fixture
def redis() -> Any:
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


@pytest.fixture(autouse=True)
def every_user_known(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake Redis has one user and no rights for reading alone; test_write_stop_nats.py moves on a real one."""
    from scripts.hive import write_stop

    monkeypatch.setattr(write_stop, "unknown", lambda redis: [])


def fill(redis: Any) -> None:
    redis.set(f"{ROOT}:text", "ü" * 900_000)
    redis.hset(f"{ROOT}:hash", mapping={f"field.{number}": f"value {number}" for number in range(1200)})
    redis.rpush(f"{ROOT}:list", *(f"row {number}" for number in range(700)))
    redis.sadd(f"{ROOT}:set", *(f"member {number}" for number in range(700)))
    redis.zadd(f"{ROOT}:scores", {f"member {number}": number / 2 for number in range(700)})
    for number in range(1, 5):
        redis.xadd(f"{ROOT}:stream", {"n": number}, id=f"{number}-1")
    redis.set(f"{ROOT}:ending", "soon", ex=5000)
    redis.hset(f"{LOGIN_ROOT}:member:m1", mapping={f"field.{number}": "v" for number in range(700)})
    redis.set("another:key", "stays")


def held(redis: Any, records: Any, side: str) -> dict[str, Any]:
    from scripts.inbox.records_move import Side, read_page

    found = Side(redis, records, side)
    page = read_page(found.redis, found.keys())
    return {key: (kept.kind, kept.value, pytest.approx(kept.ends, abs=2)) for key, kept in page.items()}


@pytest.mark.feature("swarm-record-store")
def test_every_key_moves_to_nats_and_back_as_it_was(redis: Any, records: Any) -> None:
    from scripts.inbox.record_client import GATE, ON_RECORDS, ON_REDIS, StoreClient
    from scripts.inbox.records_move import move

    fill(redis)
    before = held(redis, records, ON_REDIS)
    assert move(redis, records, ON_RECORDS, settle_s=0)["keys moved"] == len(before) == 8
    assert not any(LOGIN_ROOT in name for name in records.names())
    assert all(name.split(".")[1] == LOGIN_ROOT for name in records.logins.names()) and records.logins.names()
    assert held(redis, records, ON_RECORDS) == before and records.get(GATE).value == ON_RECORDS.encode()

    client = StoreClient(redis, lambda: records)
    client.hdel(f"{ROOT}:hash", "field.1")
    client.delete(f"{ROOT}:list")
    client.rpush(f"{ROOT}:new", "row")
    late = client.xadd(f"{ROOT}:stream", {"n": 5})
    assert [entry for entry, _ in client.xrange(f"{ROOT}:stream")] == ["1-1", "2-1", "3-1", "4-1", late]
    assert held(redis, records, ON_REDIS) == before
    after = held(redis, records, ON_RECORDS)
    move(redis, records, ON_REDIS, settle_s=0)
    assert held(redis, records, ON_REDIS) == after
    assert redis.get("another:key") == "stays" and not redis.exists(f"{ROOT}:list")


@pytest.mark.feature("swarm-record-store")
def test_a_process_that_does_not_follow_the_gate_stops_the_move(
    redis: Any, records: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox import records_move
    from scripts.inbox.record_client import GATE, ON_RECORDS, ON_REDIS

    fill(redis)
    copy: Callable[..., Any] = records_move.copy

    def meanwhile(*args: Any) -> Any:
        found = copy(*args)
        redis.incr(f"{ROOT}:written-by-an-older-release")
        return found

    monkeypatch.setattr(records_move, "copy", meanwhile)
    with pytest.raises(records_move.MoveError, match="does not follow it"):
        records_move.move(redis, records, ON_RECORDS, settle_s=0)
    assert records.get(GATE).value == ON_REDIS.encode()


@pytest.fixture
def after_copy(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Run something right after the first copy, or after the one made while the gate is held."""
    from scripts.inbox import records_move

    copy: Callable[..., Any] = records_move.copy
    made: list[int] = []

    def then(act: Callable[[], Any], number: int) -> None:
        def copied(*args: Any) -> Any:
            found = copy(*args)
            made.append(1)
            if len(made) == number:
                act()
            return found

        monkeypatch.setattr(records_move, "copy", copied)

    return then


@pytest.mark.feature("swarm-record-store")
def test_a_lease_renewed_between_the_copies_keeps_its_new_end(
    redis: Any, records: Any, after_copy: Callable[..., None]
) -> None:
    from scripts.inbox.record_client import ON_RECORDS, StoreClient
    from scripts.inbox.records_move import move

    lease = f"{ROOT}:lease"
    redis.set(lease, "holder", px=50_000)
    after_copy(lambda: redis.pexpire(lease, 90_000), 1)
    move(redis, records, ON_RECORDS, settle_s=0)
    assert StoreClient(redis, lambda: records).pexpiretime(lease) == pytest.approx(redis.pexpiretime(lease), abs=1)


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("change", ["a new key", "a renewed key", "a key taken away"])
def test_a_short_key_that_changes_while_the_gate_is_held_stops_the_move(
    redis: Any, records: Any, after_copy: Callable[..., None], change: str
) -> None:
    from scripts.inbox.record_client import GATE, ON_RECORDS, ON_REDIS
    from scripts.inbox.records_move import MoveError, move

    held = f"{ROOT}:short"
    redis.set(held, "holder", px=20_000)
    after_copy(
        {
            "a new key": lambda: redis.set(f"{ROOT}:other", "holder", px=20_000),
            "a renewed key": lambda: redis.pexpire(held, 30_000),
            "a key taken away": lambda: redis.delete(held),
        }[change],
        2,
    )
    with pytest.raises(MoveError, match="does not follow it"):
        move(redis, records, ON_RECORDS, settle_s=0)
    assert records.get(GATE).value == ON_REDIS.encode()


@pytest.mark.feature("swarm-record-store")
def test_a_key_that_ends_while_the_gate_is_held_does_not_stop_the_move(
    redis: Any, records: Any, after_copy: Callable[..., None]
) -> None:
    from scripts.inbox.record_client import ON_RECORDS
    from scripts.inbox.records_move import move

    redis.set(f"{ROOT}:ending", "soon", px=3000)
    after_copy(lambda: time.sleep(3), 2)
    assert move(redis, records, ON_RECORDS, settle_s=0)["keys moved"] == 1


@pytest.mark.feature("swarm-record-store")
def test_a_gate_a_killed_move_left_held_is_opened_by_its_owners_name(
    redis: Any, records: Any, after_copy: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    from redis.exceptions import ConnectionError as RedisConnectionError

    from scripts.inbox import records_move
    from scripts.inbox.record_client import GATE, ON_RECORDS, ON_REDIS

    redis.set(f"{ROOT}:text", "kept")
    turn: Callable[..., None] = records_move._turn

    def cut_off(*_: Any) -> None:
        raise RedisConnectionError("nats is unreachable")

    after_copy(lambda: monkeypatch.setattr(records_move, "_turn", cut_off), 2)
    with pytest.raises(RedisConnectionError):
        records_move.move(redis, records, ON_RECORDS, settle_s=0)
    monkeypatch.setattr(records_move, "_turn", turn)
    side, source, owner = records.get(GATE).value.decode().split()
    assert (side, source) == ("held", ON_REDIS)
    with pytest.raises(records_move.MoveError, match=owner):
        records_move.move(redis, records, ON_RECORDS, settle_s=0)
    with pytest.raises(records_move.MoveError, match=owner):
        records_move.release(redis, records, "somebody-else")
    records_move.release(redis, records, owner)
    assert records.get(GATE).value == ON_REDIS.encode()
    assert records_move.move(redis, records, ON_RECORDS, settle_s=0)["keys moved"] == 1


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("when", ["before the write stop", "after the last copy"])
def test_a_move_whose_gate_was_released_does_not_open_it(
    redis: Any, records: Any, after_copy: Callable[..., None], monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    from scripts.inbox import records_move
    from scripts.inbox.record_client import GATE, ON_RECORDS, ON_REDIS

    redis.set(f"{ROOT}:text", "kept")
    stop_writes: Callable[..., None] = records_move._stop_writes

    def released() -> None:
        records_move.release(redis, records, records.get(GATE).value.decode().split()[2])

    def released_first(*args: Any) -> None:
        released()
        stop_writes(*args)

    if when == "after the last copy":
        after_copy(released, 2)
    else:
        monkeypatch.setattr(records_move, "_stop_writes", released_first)
    with pytest.raises(records_move.MoveError, match="no longer this move's"):
        records_move.move(redis, records, ON_RECORDS, settle_s=0)
    assert records.get(GATE).value == ON_REDIS.encode()


@pytest.mark.feature("swarm-record-store")
def test_a_terminated_move_opens_the_gate_where_the_keys_were(
    redis: Any, records: Any, after_copy: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox import records_move
    from scripts.inbox.record_client import GATE, ON_REDIS
    from scripts.swarm import store

    redis.set(f"{ROOT}:text", "kept")
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    monkeypatch.setattr(records_move, "open_records", lambda: records)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    after_copy(lambda: os.kill(os.getpid(), signal.SIGTERM), 2)
    before = signal.getsignal(signal.SIGTERM)
    try:
        with pytest.raises(SystemExit):
            records_move.main(["to-nats", "--apply"])
    finally:
        signal.signal(signal.SIGTERM, before)
    assert records.get(GATE).value == ON_REDIS.encode()
