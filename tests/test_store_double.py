"""The storage test double answers as the production client does over a real nats-server."""

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events.record_names import LOGIN_ROOT
from scripts.storage import errors
from scripts.swarm.keyspace import ROOT
from tests.events.nats_server import running
from tests.inbox.records_backend import hold

pytestmark = pytest.mark.feature("store-test-double")
Open = Callable[[], Any]
SEAT, SEATS, LOGIN = f"{ROOT}:seat:a", f"{ROOT}:seats", f"{LOGIN_ROOT}:member:m1"


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("double") / "nats") as found:
        yield found


@pytest.fixture(params=["memory", "nats"])
def opens(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Open]:
    """Opens clients of one store. The records in NATS follow a patched time.time, as those of the double do."""
    if request.param == "memory":
        from tests.store_double import StoreDouble, StoreServer

        server = StoreServer()
        yield lambda: StoreDouble(server)
        return
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox import records as records_module
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    monkeypatch.setattr(records_module, "boot_s", lambda: time.time())
    monkeypatch.setattr(records_module, "CLOCK_S", float("inf"))
    bus = open_bus(BusConfig(backend="nats", url=request.getfixturevalue("url")))
    name = f"double-{abs(hash(request.node.name))}"
    records = Answering(bus, name, f"{name}-logins")
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    yield lambda: StoreClient(None, lambda: records)
    bus.close()


@pytest.fixture
def server() -> Any:
    from tests.store_double import StoreServer

    return StoreServer()


@pytest.fixture
def double(server: Any) -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble(server)


def _strings(client: Any) -> list[Any]:
    return [
        client.set("a", "1"),
        client.get("a"),
        client.incr("a", 4),
        client.set("a", "x", nx=True),
        client.mget("a", "b"),
        client.delete("a", "b"),
        client.exists("a"),
    ]


def _hashes(client: Any) -> list[Any]:
    return [
        client.hset("h", mapping={"a": "1", "b": "2"}),
        client.hmget("h", ["a", "c"]),
        client.hincrby("h", "a", 2),
        client.hscan("h", match="a*"),
        client.hgetall("h"),
        client.hdel("h", "a", "b"),
        client.type("h"),
    ]


def _lists(client: Any) -> list[Any]:
    return [
        client.rpush("l", "a", "b", "c"),
        client.lpush("l", "z"),
        client.lrange("l", 0, -1),
        client.lpop("l"),
        client.rpop("l"),
        client.lrem("l", 0, "a"),
        client.lindex("l", 0),
        client.llen("l"),
    ]


def _sets(client: Any) -> list[Any]:
    return [
        client.sadd("s", "a", "b"),
        client.sadd("s", "a"),
        client.srem("s", "a"),
        client.smembers("s"),
        client.zadd("z", {"a": 1, "b": 2, "c": 3}),
        client.zrange("z", 0, 1, withscores=True),
        client.zrangebyscore("z", "(1", "+inf"),
        client.zincrby("z", 5, "a"),
        client.zremrangebyrank("z", 0, 0),
        client.zrange("z", 0, -1),
    ]


def _streams(client: Any) -> list[Any]:
    return [
        [client.xadd("x", {"n": number}, id=f"{number}-1") for number in (1, 2, 3)],
        client.xrange("x"),
        client.xrange("x", min="(1-1", count=1),
        client.xrevrange("x", count=1),
        client.xdel("x", "2-1"),
        client.xrange("x"),
        client.xlen("x"),
    ]


def _scans(client: Any) -> list[Any]:
    client.set(SEAT, "eng")
    client.hset(SEATS, "a", "1")
    client.set(LOGIN, "token")
    return [
        sorted(client.scan_iter()),
        sorted(client.scan_iter(f"{ROOT}:*")),
        list(client.scan_iter(f"{ROOT}:*", _type="hash")),
        client.keys(f"{LOGIN_ROOT}:*"),
        client.scan(match=f"{ROOT}:seat:*"),
    ]


def _split_values(client: Any) -> list[Any]:
    fields = {f"field {number}": "x" * 200 for number in range(500)}
    rows = [f"row {number}" for number in range(500)]
    client.hset("h", mapping=fields)
    client.rpush("l", *rows)
    held = [client.hgetall("h") == fields, client.hlen("h"), client.lrange("l", 498, -1), client.lrange("l", 0, 0)]
    client.delete("h", "l")
    client.hset("h", "one", "1")
    return [*held, client.hgetall("h"), client.lrange("l", 0, -1)]


def _steps(client: Any) -> list[Any]:
    from scripts.inbox.record_step import Script, step

    def body(redis: Any) -> list[Any]:
        redis.set("a", "1")
        return [redis.incr("a"), redis.get("a")]

    return [step(client, body, Script("", ("a",))), client.get("a")]


CASES: list[tuple[Callable[[Any], list[Any]], list[Any]]] = [
    (_strings, [True, "1", 5, None, ["5", None], 1, 0]),
    (_hashes, [2, ["1", None], 3, (0, {"a": "3"}), {"a": "3", "b": "2"}, 2, "none"]),
    (_lists, [3, 4, ["z", "a", "b", "c"], "z", "c", 1, "b", 1]),
    (_sets, [2, 0, 1, {"b"}, 3, [("a", 1.0), ("b", 2.0)], ["b", "c"], 6.0, 1, ["c", "a"]]),
    (
        _streams,
        [
            ["1-1", "2-1", "3-1"],
            [("1-1", {"n": "1"}), ("2-1", {"n": "2"}), ("3-1", {"n": "3"})],
            [("2-1", {"n": "2"})],
            [("3-1", {"n": "3"})],
            1,
            [("1-1", {"n": "1"}), ("3-1", {"n": "3"})],
            2,
        ],
    ),
    (_scans, [sorted([SEAT, SEATS, LOGIN]), sorted([SEAT, SEATS]), [SEATS], [LOGIN], (0, [SEAT])]),
    (_split_values, [True, 500, ["row 498", "row 499"], ["row 0"], {"one": "1"}, []]),
    (_steps, [[2, "2"], "2"]),
]


@pytest.mark.parametrize(("calls", "answers"), CASES, ids=[calls.__name__.strip("_") for calls, _ in CASES])
def test_calls_answer_the_same_on_the_double_and_on_nats(
    opens: Open, calls: Callable[[Any], list[Any]], answers: list[Any]
) -> None:
    assert calls(opens()) == answers


def test_a_key_is_gone_once_its_life_has_passed_on_a_patched_clock(
    opens: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    client = opens()
    client.set("text", "1", ex=60)
    client.hset("hash", "field", "1")
    client.expire("hash", 60)
    client.set("stays", "1")
    monkeypatch.setattr(time, "time", lambda: now + 59)
    assert (client.get("text"), client.hget("hash", "field"), client.ttl("text")) == ("1", "1", 1)
    monkeypatch.setattr(time, "time", lambda: now + 61)
    assert (client.get("text"), client.hget("hash", "field"), client.ttl("text")) == (None, None, -2)
    assert client.keys() == ["stays"]


def test_a_watched_key_another_client_changed_stops_the_step_and_stores_nothing(opens: Open) -> None:
    ours, theirs = opens(), opens()
    ours.set("held", "1")
    with ours.pipeline() as pipe:
        pipe.watch("held")
        assert pipe.get("held") == "1"
        theirs.set("held", "2")
        pipe.multi()
        pipe.set("held", "3")
        pipe.set("beside", "3")
        with pytest.raises(errors.Changed):
            pipe.execute()
    assert ours.mget("held", "beside") == ["2", None]


def test_a_watched_key_nobody_changed_lets_the_step_through(opens: Open) -> None:
    client = opens()
    with client.pipeline() as pipe:
        pipe.watch("held")
        pipe.multi()
        pipe.set("held", "3")
        pipe.incr("held")
        assert pipe.execute() == [True, 4]
    assert client.get("held") == "4"


def test_a_step_with_one_refused_command_stores_none_of_it(opens: Open) -> None:
    client = opens()
    client.set("text", "x")
    pipe = client.pipeline()
    pipe.set("beside", "1")
    pipe.incr("text")
    with pytest.raises(errors.StoreRefused):
        pipe.execute()
    assert client.mget("text", "beside") == ["x", None]


def test_a_lock_is_held_by_one_client_and_a_lost_one_is_not_released(opens: Open) -> None:
    ours, theirs = opens(), opens()
    lock = ours.lock("lock", timeout=30, blocking_timeout=0.01)
    assert lock.acquire()
    assert not theirs.lock("lock", timeout=30, blocking_timeout=0.01).acquire()
    theirs.delete("lock")
    with pytest.raises(errors.LockLost):
        lock.release()


def test_a_message_reaches_who_listens_now(opens: Open) -> None:
    ours, theirs = opens(), opens()
    ours.publish("bell", "before")
    with theirs.pubsub() as heard:
        heard.subscribe("bell")
        ours.publish("bell", "one")
        ours.publish("other", "elsewhere")
        ours.pipeline().publish("bell", "two").execute()
        found = [heard.get_message(timeout=5) for _ in range(3)]
        assert heard.get_message() is None
    assert [(message["type"], message["data"]) for message in found] == [
        ("subscribe", 1),
        ("message", "one"),
        ("message", "two"),
    ]


def test_every_call_fails_while_the_server_is_cut_off_and_the_keys_outlive_it(server: Any, double: Any) -> None:
    double.set("held", "1")
    heard = double.pubsub()
    heard.subscribe("bell")
    assert heard.get_message()["type"] == "subscribe"
    server.connected = False
    calls: list[Callable[[], Any]] = [
        double.ping,
        lambda: double.get("held"),
        lambda: double.set("held", "2"),
        lambda: double.keys("*"),
        lambda: double.publish("bell", "lost"),
        lambda: double.pubsub().subscribe("bell"),
        lambda: double.pipeline().set("held", "2").execute(),
        heard.get_message,
    ]
    for call in calls:
        with pytest.raises(errors.StoreGone):
            call()
    server.connected = True
    assert double.get("held") == "1"
    with pytest.raises(errors.StoreGone):
        heard.get_message()


def test_clients_without_a_server_share_nothing(double: Any) -> None:
    from tests.store_double import StoreDouble

    double.set("held", "1")
    assert StoreDouble().get("held") is None


def test_the_hook_sees_each_command_once_as_it_is_sent(server: Any, double: Any) -> None:
    seen: list[tuple[Any, ...]] = []
    server.on_command = lambda *sent: seen.append(sent)
    double.set("a", "1")
    double.pipeline().hset("h", mapping={"f": "1"}).expire("h", 60).execute()
    double.pipeline(transaction=False).delete("a").get("a").execute()
    double.mget(["a", "b"])
    double.publish("bell", "one")
    double.keys("a*")
    assert seen == [
        ("SET", "a", "1"),
        ("HSET", "h", "f", "1"),
        ("EXPIRE", "h", 60),
        ("DEL", "a"),
        ("GET", "a"),
        ("MGET", "a", "b"),
        ("PUBLISH", "bell", "one"),
        ("SCAN", "a*"),
    ]


def test_a_command_the_hook_fails_stores_nothing_of_its_step(server: Any, double: Any) -> None:
    def fail(name: str, *_: Any) -> None:
        if name == "HSET":
            raise ValueError("planted")

    server.on_command = fail
    with pytest.raises(ValueError, match="planted"):
        double.pipeline().set("a", "1").hset("h", "f", "1").execute()
    assert double.keys() == []


@pytest.mark.parametrize("name", ["execute_command", "eval"])
def test_a_spy_no_command_passes_through_is_refused(double: Any, name: str) -> None:
    with pytest.raises(AttributeError, match="on_command"):
        setattr(double, name, print)


def test_a_write_of_a_production_key_is_refused(double: Any) -> None:
    from tests import redis_key_guard

    key = f"{redis_key_guard.PRODUCTION[0]}seat:a"
    before = len(redis_key_guard.written)
    writes: list[Callable[[], Any]] = [
        lambda: double.set(key, "1"),
        lambda: double.pipeline().hset(key, mapping={"f": "1"}).execute(),
    ]
    for write in writes:
        with pytest.raises(redis_key_guard.ProductionKey):
            write()
    caught = redis_key_guard.written[before:]
    del redis_key_guard.written[before:]
    assert caught == [key, key]
    assert double.get(key) is None


def test_a_client_that_wants_bytes_is_refused(server: Any) -> None:
    from tests.store_double import StoreDouble

    with pytest.raises(ValueError, match="text"):
        StoreDouble(server, decode_responses=False)


def test_the_calls_only_tests_make_work_on_the_double(double: Any) -> None:
    double.mset({SEAT: "1", LOGIN: "2"})
    assert (double.get(SEAT), double.get(LOGIN), double.dbsize()) == ("1", "2", 2)
    assert double.flushall()
    assert double.dbsize() == 0
    double.set(SEAT, "3")
    assert double.flushdb()
    assert double.get(SEAT) is None
    double.close()


def test_a_pipeline_shows_what_it_holds(double: Any) -> None:
    pipe = double.pipeline()
    assert pipe.watching is False
    pipe.watch("a")
    assert pipe.watching is True
    pipe.multi()
    pipe.delete("a")
    pipe.set("a", "1")
    assert [args for args, _ in pipe.command_stack] == [("DEL", "a"), ("SET", "a", "1")]
    pipe.execute()
    assert (pipe.watching, pipe.command_stack) == (False, [])


def test_a_rerun_on_nats_keeps_the_keys_of_the_double_there(url: str, tmp_path: Path) -> None:
    test = f"tests/{Path(__file__).name}::{test_the_calls_only_tests_make_work_on_the_double.__name__}"
    hold(url, test, tmp_path / "stored")
