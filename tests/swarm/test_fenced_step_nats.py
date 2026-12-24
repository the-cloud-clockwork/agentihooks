"""One fenced batch does the same on Redis, by its script, and on NATS records, by its step."""

import os
import random
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scripts.tick.adapters.records_redis import META, RedisRecords
from scripts.tick.ports.records import BLIND, FencedBatch, LeaseFence, RecordWrite, RevisionConflict, StaleLease
from tests.events.nats_server import running

ROOT = Path(__file__).resolve().parents[2]
WITHOUT_NATS = """
import sys
sys.modules["nats"] = None
import fakeredis
import scripts.storage.redis_backend
from scripts.tick.adapters.records_redis import RedisRecords
from scripts.tick.ports.records import FencedBatch, RecordWrite, RevisionConflict
port = RedisRecords(fakeredis.FakeRedis(decode_responses=True))
batch = FencedBatch((RecordWrite("put", "fences", "a", 0, 7),))
print(port.fenced_batch("sw", batch), port.record("sw", "fences", "a").value)
try:
    port.fenced_batch("sw", batch)
except RevisionConflict as refused:
    print(type(refused).__name__)
print("scripts.inbox.record_client" in sys.modules)
"""
SECTIONS = ("fences", "claims", "grants")
KEYS = ("a", "b", "with.dot", "ü")
LEASE = {"owner": "home", "epoch": 3, "expires_at": 100}
FENCES = (None, LeaseFence("home", 3, 99), LeaseFence("", 3, 99), LeaseFence("other", 3, 99), LeaseFence("home", 4, 99))
LATE = LeaseFence("home", 3, 100)


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("fence") / "nats") as found:
        yield found


@pytest.fixture
def on_records(url: str, request: pytest.FixtureRequest) -> Iterator[RedisRecords]:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    bus = open_bus(BusConfig(backend="nats", url=url))
    records = Answering(bus, f"fence-{abs(hash(request.node.name))}")
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    yield RedisRecords(StoreClient(None, lambda: records), touched="shared")
    bus.close()


@pytest.fixture
def on_redis() -> RedisRecords:
    import fakeredis

    return RedisRecords(fakeredis.FakeRedis(decode_responses=True), touched="shared")


def put(section: str, key: str, value: object, expected: int = BLIND) -> RecordWrite:
    return RecordWrite("put", section, key, expected, value)


def answer(port: RedisRecords, batch: FencedBatch) -> Any:
    try:
        return port.fenced_batch("sw", batch)
    except (StaleLease, RevisionConflict) as refused:
        return type(refused).__name__, str(refused).split(" script:")[0]


def stored(port: RedisRecords) -> Any:
    log = [fields for _, fields in port.redis.xrange(port.log_key("sw"))]
    return (
        port.sections("sw", (*SECTIONS, META)),
        log,
        port.redis.hgetall("shared"),
        port.redis.get(port.revision_key("sw")),
    )


def some_batch(pick: random.Random, port: RedisRecords, number: int) -> FencedBatch:
    writes: list[RecordWrite] = []
    for _ in range(pick.randint(0, 5)):
        section, key = pick.choice(SECTIONS), pick.choice(KEYS)
        held = port.record("sw", section, key)
        revision = 0 if held is None else held.revision
        expected = pick.choice((BLIND, BLIND, revision, revision, revision, revision + 1, 0))
        kind = pick.choice(("put", "put", "put", "delete", "check"))
        writes.append(RecordWrite(kind, section, key, expected, {"n": number, "text": "ü" * number}))
    return FencedBatch(tuple(writes), pick.choice((*FENCES, LATE)))


@pytest.mark.feature("fenced-batch-on-records")
@pytest.mark.parametrize("leased", [True, False])
def test_random_batches_answer_refuse_and_store_the_same(
    on_redis: RedisRecords, on_records: RedisRecords, leased: bool
) -> None:
    pick = random.Random(7)
    ports = (on_redis, on_records)
    if leased:
        for port in ports:
            port.fenced_batch("sw", FencedBatch((put(META, "lease", LEASE),)))
    answers: list[Any] = []
    for number in range(80):
        batch = some_batch(pick, on_redis, number)
        redis, records = (answer(port, batch) for port in ports)
        assert records == redis, batch
        answers.append(redis)
        assert stored(on_records) == stored(on_redis)
    kinds = {found if isinstance(found, int) else found[0] for found in answers}
    assert {"RevisionConflict", "StaleLease"} <= kinds and len(kinds) > 4


@pytest.mark.feature("fenced-batch-on-records")
@pytest.mark.parametrize("side", ["redis", "records"])
def test_a_refused_batch_on_a_pipeline_raises_from_execute_and_stores_nothing(
    side: str, request: pytest.FixtureRequest
) -> None:
    from scripts.storage.errors import StoreRefused

    port: RedisRecords = request.getfixturevalue(f"on_{side}")
    with port.redis.pipeline() as pipe:
        pipe.watch("watched")
        pipe.multi()
        port.queue_batch(pipe, "sw", FencedBatch((put("fences", "a", 1),), LeaseFence("home", 3, 1)))
        with pytest.raises(StoreRefused, match="FENCE_STALE no controller lease"):
            pipe.execute()
    assert port.record("sw", "fences", "a") is None
    assert port.redis.get(port.revision_key("sw")) is None


@pytest.mark.feature("fenced-batch-on-records")
def test_a_fenced_batch_commits_on_plain_redis_where_nats_is_not_installed() -> None:
    environ = {name: value for name, value in os.environ.items() if name != "AGENTIHOOKS_SWARM_STORE"}
    found = subprocess.run(
        [sys.executable, "-c", WITHOUT_NATS], cwd=ROOT, env=environ, capture_output=True, text=True, check=True
    )
    assert found.stdout.split() == ["1", "7", "RevisionConflict", "False"]


@pytest.mark.feature("fenced-batch-on-records")
def test_racing_batches_on_one_record_each_count_once(on_records: RedisRecords) -> None:
    def add(_: int) -> None:
        while True:
            held = on_records.record("sw", "fences", "a")
            total = 0 if held is None else held.value
            assert isinstance(total, int)
            write = put("fences", "a", total + 1, 0 if held is None else held.revision)
            try:
                on_records.fenced_batch("sw", FencedBatch((write,)))
                return
            except RevisionConflict:
                continue

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(add, range(24)))
    found = on_records.record("sw", "fences", "a")
    assert found is not None and found.value == 24
    assert on_records.redis.get(on_records.revision_key("sw")) == "24"
