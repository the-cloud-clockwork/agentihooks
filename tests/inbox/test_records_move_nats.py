from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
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
    found = Answering(bus, f"swarm-{tmp_path.name}")
    found.provision()
    yield found
    bus.close()


@pytest.fixture
def redis() -> Any:
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


def fill(redis: Any) -> None:
    redis.set(f"{ROOT}:text", "ü" * 900_000)
    redis.hset(f"{ROOT}:hash", mapping={f"field.{number}": f"value {number}" for number in range(1200)})
    redis.rpush(f"{ROOT}:list", *(f"row {number}" for number in range(700)))
    redis.sadd(f"{ROOT}:set", *(f"member {number}" for number in range(700)))
    redis.zadd(f"{ROOT}:scores", {f"member {number}": number / 2 for number in range(700)})
    for number in range(1, 5):
        redis.xadd(f"{ROOT}:stream", {"n": number}, id=f"{number}-1")
    redis.set(f"{ROOT}:ending", "soon", ex=5000)
    redis.set("another:key", "stays")


def held(redis: Any, records: Any, side: str) -> dict[str, Any]:
    from scripts.inbox.records_move import Side, read_page

    found = Side(redis, records, side)
    return {key: (kept.kind, kept.value, kept.ends > 0) for key, kept in read_page(found.redis, found.keys()).items()}


@pytest.mark.feature("swarm-record-store")
def test_every_key_moves_to_nats_and_back_as_it_was(redis: Any, records: Any) -> None:
    from scripts.inbox.record_client import GATE, ON_RECORDS, ON_REDIS, StoreClient
    from scripts.inbox.records_move import move

    fill(redis)
    before = held(redis, records, ON_REDIS)
    assert move(redis, records, ON_RECORDS, settle_s=0)["keys moved"] == len(before) == 7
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
