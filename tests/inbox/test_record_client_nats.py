import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import LockError, LockNotOwnedError, RedisError, WatchError

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox import record_client, record_layout, record_sweep
from scripts.inbox import records as records_module
from scripts.inbox.record_client import GATE, HELD, ON_RECORDS, ON_REDIS, Script, StoreClient, step
from scripts.inbox.record_store import Answering, Commands
from scripts.inbox.records import BOOT_CLOCK, boot_s
from scripts.swarm import store
from tests.events.nats_server import running

pytestmark = pytest.mark.xdist_group("nats-inbox")
MANY = 1500
ROOT = Path(__file__).resolve().parents[2]
OPENED_WITHOUT_NATS = """
import sys
sys.modules["nats"] = None
import redis
from scripts.swarm import store
try:
    client = store._pooled_client(redis.Redis.from_url, "redis://127.0.0.1:1/0", 0)
except ModuleNotFoundError as error:
    print(type(error).__name__)
else:
    print(type(client).__name__, "scripts.inbox.record_client" in sys.modules)
"""


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("client") / "nats") as found:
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
    return StoreClient(None, lambda: records)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def __getattr__(self, name: str) -> Any:
        def command(*args: Any, **kwargs: Any) -> Any:
            self.calls.append((name, *args))
            return self if name == "pipeline" else []

        return command


class Plain(dict[str, str]):
    def set(self, key: str, value: str) -> bool:
        self[key] = value
        return True


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize(
    ("setting", "answer"),
    [(None, "Redis False"), ("redis", "Redis False"), ("records", "ModuleNotFoundError")],
)
def test_the_client_is_plain_redis_while_the_setting_is_off(setting: str | None, answer: str) -> None:
    environ = {name: value for name, value in os.environ.items() if name != "AGENTIHOOKS_SWARM_STORE"}
    environ |= {"AGENTIHOOKS_SWARM_STORE": setting} if setting else {}
    found = subprocess.run(
        [sys.executable, "-c", OPENED_WITHOUT_NATS], cwd=ROOT, env=environ, capture_output=True, text=True, check=True
    )
    assert found.stdout.strip() == answer


@pytest.mark.feature("swarm-record-store")
def test_the_client_follows_the_gate_while_the_setting_is_records(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE", "records")
    redis = Recorder()
    client = store._pooled_client(lambda url, **options: redis, "redis://follows-the-gate", 0)
    assert isinstance(client, StoreClient) and client.base is redis


@pytest.mark.feature("swarm-record-store")
def test_a_client_that_waits_for_the_move_sends_redis_only_what_it_was_asked(records: Answering) -> None:
    redis = Recorder()
    waiting = StoreClient(redis, lambda: records)
    waiting.incr("a")
    with waiting.pipeline() as pipe:
        pipe.watch("a")
        pipe.multi()
        pipe.set("a", 1)
        pipe.execute()
    step(waiting, lambda commands: commands.get("a"), Script("return 1", ("a",), (2,)))
    sent = [call for call in redis.calls if call[0] != "reset"]
    assert sent == [
        ("incr", "a"), ("pipeline",), ("watch", "a"), ("multi",), ("set", "a", 1), ("execute",),
        ("eval", "return 1", 1, "a", 2),
    ]  # fmt: skip


@pytest.mark.feature("swarm-record-store")
def test_a_watched_key_that_changed_stops_the_transaction_whatever_part_of_it_changed(client: StoreClient) -> None:
    client.hset("big", mapping={f"f{number}": "v" for number in range(MANY)})
    for key, write in {
        "big": lambda: client.hset("big", "f7", "other"),
        "new": lambda: client.sadd("new", "first"),
    }.items():
        with client.pipeline() as pipe:
            pipe.watch(key)
            write()
            pipe.multi()
            pipe.set("done", key)
            with pytest.raises(WatchError):
                pipe.execute()
    assert client.get("done") is None and client.hget("big", "f7") == "other"
    with client.pipeline() as pipe:
        pipe.watch("big")
        assert pipe.hlen("big") == MANY
        pipe.multi()
        pipe.set("done", "yes")
        pipe.hdel("big", "f7")
        pipe.publish("bell", "x")
        assert pipe.execute() == [True, 1, 0]
    assert client.hlen("big") == MANY - 1 == len(client.hgetall("big"))


@pytest.mark.feature("swarm-record-store")
def test_large_values_split_grow_and_shrink(client: StoreClient) -> None:
    client.rpush("list", *(str(number) for number in range(MANY)))
    client.lpush("list", "first")
    client.ltrim("list", 1, 20)
    assert client.lrange("list", 0, -1) == [str(number) for number in range(20)]
    long = "x" * (3 * record_layout.PIECE + 5)
    client.hset("hash", "long", long)
    client.set("text", long)
    assert client.hgetall("hash") == {"long": long} and client.get("text") == long
    client.hset("hash", "long", "short")
    assert client.hgetall("hash") == {"long": "short"}
    client.zadd("scores", {f"m{number}": number for number in range(MANY)})
    assert client.zrangebyscore("scores", MANY - 2, "+inf") == [f"m{MANY - 2}", f"m{MANY - 1}"]
    assert client.delete("list", "hash", "scores", "text") == 4 and [*client.scan_iter("*")] == []


@pytest.mark.feature("swarm-record-store")
def test_the_newest_of_a_long_stream_are_read_without_the_rest(
    client: StoreClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for start in range(0, 5000, 500):
        with client.pipeline() as pipe:
            for number in range(start, start + 500):
                pipe.xadd("rows", {"n": str(number)}, id=f"{number + 1}-0")
            pipe.execute()
    below, whole = client.store.records.below, list[str]()

    def noted(root: str, *args: Any) -> Any:
        whole.append(root)
        return below(root, *args)

    monkeypatch.setattr(client.store.records, "below", noted)
    newest = client.xrevrange("rows", count=2000)
    assert [fields["n"] for _, fields in newest] == [str(number) for number in range(4999, 2999, -1)]
    assert whole == []
    assert len(client.xrange("rows")) == 5000 and len(whole) == 1


@pytest.mark.feature("swarm-record-store")
def test_the_sweep_drops_only_the_parts_no_key_uses(
    client: StoreClient, records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.hset("a:gone", mapping={f"f{number}": "v" for number in range(600)})
    client.hset(
        "a:kept", mapping={f"f{number}": "x" * (record_layout.PIECE + 1 if number < 1 else 1) for number in range(600)}
    )
    client.rpush("a:list", *(str(number) for number in range(600)))
    client.ltrim("a:list", 200, -1)
    client.delete("a:gone")
    whole = (client.hgetall("a:kept"), client.lrange("a:list", 0, -1))
    sweeper = record_sweep.Sweeper(records)
    assert sweeper.sweep() == record_sweep.Swept(800, 200, False)
    monkeypatch.setattr(record_sweep, "UNNAMED_MS", -1)
    assert sweeper.sweep() == record_sweep.Swept(800, 600, False)
    assert sweeper.sweep() == record_sweep.Swept(800, 0, False)
    assert (client.hgetall("a:kept"), client.lrange("a:list", 0, -1)) == whole
    assert len(records.notes(record_layout.PARTS)) == 600 + 2 + 400


@pytest.mark.feature("swarm-record-store")
def test_every_racing_change_of_one_split_hash_is_kept(url: str, client: StoreClient, records: Answering) -> None:
    bucket = records.bucket
    client.hset("counts", mapping={f"f{number}": "0" for number in range(600)})
    buses = [open_bus(BusConfig(backend="nats", url=url)) for _ in range(4)]

    def add(bus: Any) -> None:
        mine = StoreClient(None, lambda: Answering(bus, bucket))
        for number in range(25):
            mine.hincrby("counts", f"f{number % 5}")

    try:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(add, buses))
    finally:
        for bus in buses:
            bus.close()
    assert sum(int(count) for count in client.hvals("counts")) == 100


@pytest.mark.feature("swarm-record-store")
def test_a_step_sees_its_own_changes_and_stores_nothing_when_it_raises(client: StoreClient) -> None:
    def move(redis: Commands) -> int:
        redis.rpush("to", redis.lpop("from"))
        if redis.llen("to") > 1:
            raise RedisError("refused")
        return redis.llen("from")

    client.rpush("from", "a", "b")
    script = Script("unused", ("from", "to"))
    assert step(client, move, script) == 1
    with pytest.raises(RedisError, match="refused"):
        step(client, move, script)
    assert client.lrange("from", 0, -1) == ["b"] and client.lrange("to", 0, -1) == ["a"]
    with client.pipeline() as pipe:
        pipe.set("before", 1)
        step(pipe, lambda redis: redis.incr("before"), Script("unused", ("before",)))
        assert pipe.execute() == [True, 2]


@pytest.mark.feature("swarm-record-store")
def test_a_scan_lists_live_keys_by_pattern_and_type(client: StoreClient) -> None:
    client.set("a:b:one", 1)
    client.sadd("a:b:two", 1)
    client.set("a:bc", 1)
    client.set("a:b:gone", 1, px=1)
    client.set("a:b:dropped", 1)
    client.delete("a:b:dropped")
    client.set("a:b:with.dot@x", 1)
    assert sorted(client.scan_iter("a:b:*")) == ["a:b:one", "a:b:two", "a:b:with.dot@x"]
    assert client.scan(match="a:*", _type="set") == (0, ["a:b:two"])
    assert [*client.scan_iter("a:bc")] == ["a:bc"] and [*client.scan_iter("a:none")] == []


@pytest.mark.feature("swarm-record-store")
def test_a_lock_is_held_by_one_and_ends_by_itself(client: StoreClient) -> None:
    with client.lock("lock", timeout=30, blocking_timeout=1):
        with pytest.raises(LockError), client.lock("lock", timeout=30, blocking_timeout=0.2):
            pass
    ended = client.lock("lock", timeout=0.2, blocking_timeout=1)
    assert ended.acquire()
    with client.lock("lock", timeout=30, blocking_timeout=5) as after:
        with pytest.raises(LockNotOwnedError):
            ended.release()
        assert client.get("lock") == after.token


@pytest.mark.feature("swarm-record-store")
def test_a_published_message_reaches_a_listener(client: StoreClient) -> None:
    listener = client.pubsub()
    listener.subscribe("bell")
    assert listener.get_message(timeout=1)["type"] == "subscribe"
    assert listener.get_message(timeout=0) is None
    client.publish("bell", "eng-1@sw")
    assert listener.get_message(timeout=5)["data"] == "eng-1@sw"
    listener.close()


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("side", [ON_REDIS, ON_RECORDS])
def test_a_listener_in_a_with_statement_is_closed_at_its_end(records: Answering, side: str) -> None:
    import fakeredis

    gate(records, side)
    client = StoreClient(fakeredis.FakeRedis(decode_responses=True), lambda: records)
    with client.pubsub() as listener:
        listener.subscribe("bell")
        assert listener.get_message(timeout=5)["type"] == "subscribe"
        client.publish("bell", "eng-1@sw")
        assert listener.get_message(timeout=5)["data"] == "eng-1@sw"
        assert listener.subscribed
    assert not listener.subscribed


@pytest.mark.feature("swarm-record-store")
def test_a_command_waits_while_the_keys_move_and_then_runs_where_they_are(
    records: Answering, monkeypatch: pytest.MonkeyPatch
) -> None:
    redis = Plain()
    monkeypatch.setattr(record_client, "MEMO_S", 0.0)
    moving = StoreClient(redis, lambda: records)
    moving.set("where", "redis")
    gate(records, HELD)
    opened = threading.Timer(0.6, gate, (records, ON_RECORDS))
    opened.start()
    moving.set("where", "records")
    assert redis.get("where") == "redis" and moving.get("where") == "records"
    gate(records, HELD)
    monkeypatch.setattr(record_client, "HELD_S", 0.3)
    with pytest.raises(RedisConnectionError, match="moving"):
        moving.get("where")
    gate(records, ON_REDIS)
    assert moving.get("where") == "redis"
    opened.join()


@pytest.mark.feature("swarm-record-store")
def test_a_missing_bucket_is_refused_and_one_without_a_gate_means_redis(url: str, records: Answering) -> None:
    redis = Plain(where="redis")
    assert StoreClient(redis, lambda: records).get("where") == "redis"
    bus = open_bus(BusConfig(backend="nats", url=url))
    try:
        lost = StoreClient(redis, lambda: Answering(bus, "swarm-never-made"))
        with pytest.raises(RedisConnectionError, match="stream not found"):
            lost.get("where")
        with pytest.raises(RedisConnectionError, match="stream not found"):
            lost.set("where", "written")
    finally:
        bus.close()
    assert redis == {"where": "redis"}


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("counted", [True, False], ids=["the boot clock counts sleep", "only the wall clock does"])
def test_a_host_that_slept_through_the_move_asks_where_the_keys_are(
    records: Answering, monkeypatch: pytest.MonkeyPatch, counted: bool
) -> None:
    redis, slept, wall = Plain(), 0.0, time.time
    monkeypatch.setattr(records_module, "boot_s", lambda: time.monotonic() + slept * counted)
    monkeypatch.setattr(time, "time", lambda: wall() + slept)
    monkeypatch.setattr(record_client, "MEMO_S", 20.0)
    client = StoreClient(redis, lambda: records)
    client.set("where", "redis")
    gate(records, ON_RECORDS)
    slept = 60.0
    client.set("where", "records")
    assert redis.get("where") == "redis" and client.get("where") == "records"


@pytest.mark.feature("swarm-record-store")
def test_the_boot_clock_counts_the_time_a_host_slept() -> None:
    assert BOOT_CLOCK == time.CLOCK_BOOTTIME
    assert boot_s() == pytest.approx(time.clock_gettime(time.CLOCK_BOOTTIME), abs=1)


@pytest.mark.feature("swarm-record-store")
def test_a_command_without_an_answer_on_records_is_refused_by_name(client: StoreClient) -> None:
    kept = client.register_script("return 1")
    with pytest.raises(NotImplementedError, match="eval"):
        kept(["a"], [1])
    with client.pipeline() as pipe, pytest.raises(NotImplementedError, match="bitcount"):
        pipe.set("a", 1)
        pipe.bitcount("a")
        pipe.execute()
    assert client.get("a") is None
