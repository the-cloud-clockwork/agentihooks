"""The store double answers as the production client does over a real nats-server, by one table run on both."""

import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scripts.storage.errors import Changed, LockFailed, LockLost, StoreGone, StoreRefused
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened

ROOT = Path(__file__).resolve().parents[1]
MANY = 900
Clients = tuple[Any, Any]
RERUN = """
def test_the_double_keeps_its_keys_in_nats():
    from tests.store_double import StoreDouble, StoreServer

    server = StoreServer()
    StoreDouble(server).hset("a", "f", "v")
    client = StoreDouble(server=server)
    assert client.hgetall("a") == {"f": "v"}
    assert type(client.store.records.bus).__name__ != "MemoryBus"
    bell = client.pubsub()
    bell.subscribe("bell")
    client.publish("bell", "rang")
    assert [bell.get_message(timeout=5)["data"] for _ in range(2)] == [1, "rang"]
    bell.close()
    assert client.flushall() and client.dbsize() == 0
"""


class Clock:
    ahead = 0.0


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    moved, real = Clock(), time.time
    monkeypatch.setattr(time, "time", lambda: real() + moved.ahead)
    return moved


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("double") / "nats") as found:
        yield found


@pytest.fixture(params=["double", "nats"])
def clients(request: pytest.FixtureRequest, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Iterator[Clients]:
    """Two clients of one store. The records on the server follow the patched clock as records_backend has them do."""
    from scripts.inbox import records
    from scripts.inbox.record_client import StoreClient
    from tests.store_double import StoreDouble, StoreServer

    if request.param == "double":
        server = StoreServer()
        yield StoreDouble(server), StoreDouble(server=server)
        return
    url = request.getfixturevalue("url")
    monkeypatch.setattr(records, "boot_s", lambda: time.time())
    monkeypatch.setattr(records, "CLOCK_S", float("inf"))
    with opened(url, f"double-{abs(hash(request.node.name))}") as client:
        yield client, StoreClient(None, lambda: client.store.records)


def _strings(one: Any, two: Any) -> list[Any]:
    return [
        one.set("a", 1), two.incr("a"), one.set("a", 9, nx=True), one.set("new", "x", nx=True), two.get("a"),
        one.mget("a", "none", "new"), one.getdel("new"), two.exists("new", "a"), one.type("a"), one.get("none"),
        one.delete("a", "none"), two.get("a"),
    ]  # fmt: skip


def _hashes(one: Any, two: Any) -> list[Any]:
    return [
        one.hset("h", mapping={"a": 1, "b": "two"}), two.hset("h", "a", 2), two.hget("h", "a"), one.hincrby("h", "a", 3),
        one.hmget("h", ["a", "c"]), sorted(two.hgetall("h").items()), one.hdel("h", "a", "b"), two.exists("h"),
    ]  # fmt: skip


def _lists(one: Any, two: Any) -> list[Any]:
    return [
        one.rpush("l", "b", "c", "b"), two.lpush("l", "a"), one.lrange("l", 0, -1), one.lrem("l", 1, "b"),
        two.lpop("l"), two.rpop("l"), one.lindex("l", 0), one.ltrim("l", 1, 0), two.exists("l"),
    ]  # fmt: skip


def _sets(one: Any, two: Any) -> list[Any]:
    return [
        one.sadd("s", "a", "b"), two.sadd("s", "a"), sorted(two.smembers("s")), one.sismember("s", "a"),
        one.srem("s", "a", "z"), two.scard("s"),
    ]  # fmt: skip


def _sorted_sets(one: Any, two: Any) -> list[Any]:
    return [
        one.zadd("z", {"a": 2, "b": 1, "c": 3}), two.zrange("z", 0, -1), two.zrangebyscore("z", "(1", "+inf"),
        one.zincrby("z", 5, "b"), two.zrevrange("z", 0, 0, withscores=True), one.zremrangebyscore("z", 0, 2),
        two.zcard("z"), two.zscore("z", "none"),
    ]  # fmt: skip


def _streams(one: Any, two: Any) -> list[Any]:
    for number in range(1, 6):
        one.xadd("x", {"n": number}, id=f"{number}-0")
    return [
        two.xrange("x", "2-0", "3-0"), two.xrevrange("x", count=1), one.xdel("x", "2-0"), two.xlen("x"),
        [name for name, _ in two.xrange("x", min="(1-0")], one.xadd("x", {"n": 6}, id="6-0", maxlen=2),
        [name for name, _ in one.xrange("x")],
    ]  # fmt: skip


def _scans(one: Any, two: Any) -> list[Any]:
    one.set("a:b:one", 1)
    one.sadd("a:b:two", 1)
    one.set("a:b:with.dot@x", 1)
    one.set("a:bc", 1)
    two.set("a:b:gone", 1)
    two.delete("a:b:gone")
    return [
        sorted(two.scan_iter("a:b:*")), two.scan(match="a:*", _type="set"), sorted(two.keys("a:b*")),
        [*one.scan_iter("a:none")], [*one.scan_iter("a:bc")],
    ]  # fmt: skip


def _split_values(one: Any, two: Any) -> list[Any]:
    one.hset("big", mapping={f"f{number}": number for number in range(MANY)})
    one.rpush("long", *range(MANY))
    one.set("text", "x" * 1_500_000)
    one.hdel("big", "f7")
    return [
        two.hlen("big"), len(two.hgetall("big")), two.hget("big", "f8"), two.lrange("long", -2, -1),
        len(two.get("text")), one.delete("big", "long", "text"), [*two.scan_iter("*")],
    ]  # fmt: skip


def _pipelines(one: Any, two: Any) -> list[Any]:
    with one.pipeline() as pipe:
        staged = pipe.set("a", 1) is pipe and pipe.incr("a") is pipe
        unseen = two.get("a")
        answers = pipe.execute()
    with one.pipeline() as pipe:
        pipe.watch("a")
        read = pipe.get("a")
        pipe.multi()
        pipe.set("a", int(read) + 1)
        watched = pipe.execute()
    raised = two.transaction(lambda held: held.multi() or held.incr("a"), "a")
    return [staged, unseen, answers, read, watched, raised, two.get("a")]


CASES: dict[str, tuple[Callable[[Any, Any], list[Any]], list[Any]]] = {
    "strings": (_strings, [True, 2, None, True, "2", ["2", None, "x"], "x", 1, "string", None, 1, None]),
    "hashes": (_hashes, [2, 0, "2", 5, ["5", None], [("a", "5"), ("b", "two")], 2, 0]),
    "lists": (_lists, [3, 4, ["a", "b", "c", "b"], 1, "a", "b", "c", True, 0]),
    "sets": (_sets, [2, 0, ["a", "b"], 1, 1, 1]),
    "sorted sets": (_sorted_sets, [3, ["b", "a", "c"], ["a", "c"], 6.0, [("b", 6.0)], 1, 2, None]),
    "streams": (
        _streams,
        [
            [("2-0", {"n": "2"}), ("3-0", {"n": "3"})], [("5-0", {"n": "5"})], 1, 4, ["3-0", "4-0", "5-0"], "6-0",
            ["5-0", "6-0"],
        ],
    ),
    "scans": (
        _scans,
        [
            ["a:b:one", "a:b:two", "a:b:with.dot@x"], (0, ["a:b:two"]),
            ["a:b:one", "a:b:two", "a:b:with.dot@x", "a:bc"], [], ["a:bc"],
        ],
    ),
    "split values": (_split_values, [MANY - 1, MANY - 1, "8", ["898", "899"], 1_500_000, 3, []]),
    "pipelines": (_pipelines, [True, None, [True, 2], "2", [True], [4], "4"]),
}  # fmt: skip


@pytest.mark.feature("store-test-double")
@pytest.mark.parametrize("case", CASES)
def test_the_double_gives_the_answers_of_the_production_client(clients: Clients, case: str) -> None:
    run, expected = CASES[case]
    assert run(*clients) == expected


@pytest.mark.feature("store-test-double")
def test_a_key_is_gone_once_its_life_has_passed_on_a_patched_clock(clients: Clients, clock: Clock) -> None:
    one, two = clients
    one.set("text", "v", ex=60)
    one.hset("hash", "f", "v")
    one.expire("hash", 120)
    one.set("kept", "v")
    clock.ahead = 59.0
    assert two.get("text") == "v" and 0 <= two.ttl("text") <= 1
    clock.ahead = 61.0
    assert two.get("text") is None and two.hget("hash", "f") == "v"
    clock.ahead = 100_000.0
    assert [two.exists("text"), two.hgetall("hash"), two.ttl("hash"), two.ttl("kept")] == [0, {}, -2, -1]
    assert [*two.scan_iter("*")] == ["kept"] and two.set("text", "again", nx=True)


@pytest.mark.feature("store-test-double")
@pytest.mark.parametrize("change", ["written", "made", "deleted"])
def test_a_watched_key_that_changed_raises_our_error_and_stores_nothing(clients: Clients, change: str) -> None:
    one, two = clients
    if change != "made":
        one.set("held", "before")
    with one.pipeline() as pipe:
        pipe.watch("held")
        if change == "deleted":
            two.delete("held")
        else:
            two.set("held", "after")
        pipe.multi()
        pipe.set("held", "mine")
        pipe.rpush("beside", "mine")
        with pytest.raises(Changed):
            pipe.execute()
    assert two.get("held") == (None if change == "deleted" else "after") and two.exists("beside") == 0


@pytest.mark.feature("store-test-double")
def test_a_step_that_is_refused_stores_none_of_its_commands(clients: Clients) -> None:
    one, two = clients
    one.set("text", "v")
    with one.pipeline() as pipe:
        pipe.set("first", 1)
        pipe.rpush("text", "x")
        with pytest.raises(StoreRefused, match="WRONGTYPE"):
            pipe.execute()
    assert two.get("first") is None and two.get("text") == "v"


@pytest.mark.feature("store-test-double")
def test_threads_that_change_one_key_lose_no_change(clients: Clients) -> None:
    one, two = clients
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda number: (one, two)[number % 2].hincrby("counts", "f"), range(40)))
    assert one.hget("counts", "f") == "40"


@pytest.mark.feature("store-test-double")
def test_a_lock_is_held_by_one_client_and_lost_with_its_key(clients: Clients) -> None:
    one, two = clients
    with one.lock("lock", timeout=30, blocking_timeout=1):
        with pytest.raises(LockFailed), two.lock("lock", timeout=30, blocking_timeout=0.1):
            pass
    lost = one.lock("lock", timeout=30, blocking_timeout=1)
    assert lost.acquire()
    two.delete("lock")
    with pytest.raises(LockLost):
        lost.release()


@pytest.mark.feature("store-test-double")
def test_a_published_message_reaches_the_clients_that_listen(clients: Clients) -> None:
    one, two = clients
    one.publish("bell", "before")
    listener = two.pubsub()
    listener.subscribe("bell")
    assert listener.get_message(timeout=1)["type"] == "subscribe" and listener.get_message(timeout=0) is None
    one.publish("bell", "eng-1@sw")
    one.publish("other", "unheard")
    with one.pipeline() as pipe:
        pipe.set("a", 1)
        pipe.publish("bell", "with a step")
        assert pipe.execute() == [True, 0]
    assert [listener.get_message(timeout=5)["data"] for _ in range(2)] == ["eng-1@sw", "with a step"]
    listener.close()
    one.publish("bell", "after")
    assert listener.get_message(timeout=0) is None


@pytest.fixture
def double() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.mark.feature("store-test-double")
def test_every_command_raises_our_error_while_the_store_is_cut_off(double: Any) -> None:
    double.set("a", 1)
    listener = double.pubsub()
    listener.subscribe("bell")
    assert listener.get_message()["type"] == "subscribe"
    pipe = double.pipeline().set("a", 2)
    double.server.connected = False
    for call in (
        double.ping, lambda: double.get("a"), lambda: double.set("a", 2), pipe.execute, lambda: double.scan_iter("*"),
        lambda: double.publish("bell", "x"), lambda: double.pipeline().watch("a"), listener.get_message, double.flushall,
    ):  # fmt: skip
        with pytest.raises(StoreGone):
            call()
    double.server.connected = True
    assert double.get("a") == "1"
    with pytest.raises(StoreGone):
        listener.get_message()


@pytest.mark.feature("store-test-double")
def test_a_question_about_logins_is_answered_as_where_no_redis_runs(double: Any) -> None:
    assert double.acl_setuser("hive-m1", enabled=True) is True
    assert double.acl_whoami() == "" and double.acl_getuser("hive-m1") is None and double.acl_deluser("hive-m1") is None
    assert double.config_get("maxmemory") == {} and double.keys("*") == []
    with pytest.raises(NotImplementedError, match="acl_users"):
        double.acl_users()


@pytest.mark.feature("store-test-double")
def test_settings_of_connections_are_taken_and_a_count_of_them_is_refused(double: Any) -> None:
    double.get_connection_kwargs()["socket_timeout"] = 1
    double.set_retry(None)
    double.connection_pool.reset()
    with pytest.raises(AttributeError):
        double.connection_pool.max_connections = 1


@pytest.mark.feature("store-test-double")
def test_the_hook_sees_each_command_as_redis_would_be_sent_it(double: Any) -> None:
    sent: list[tuple[Any, ...]] = []
    double.server.on_command = lambda *command: sent.append(command)
    double.set("a", 1, ex=60, nx=True)
    double.hset("h", mapping={"f": "v"})
    double.zadd("z", {"m": 1})
    double.delete("a", "b")
    list(double.scan_iter("a*"))
    with double.pipeline() as pipe:
        pipe.watch("a")
        pipe.get("a")
        pipe.multi()
        pipe.hget("h", "f")
        assert pipe.watching and pipe.command_stack == [(("HGET", "h", "f"), {})]
        pipe.execute()
    with double.pipeline(transaction=False) as pipe:
        pipe.incr("a").execute()
    assert sent == [
        ("SET", "a", 1, "EX", 60, "NX"), ("HSET", "h", "f", "v"), ("ZADD", "z", 1, "m"), ("DEL", "a", "b"),
        ("SCAN", 0, "MATCH", "a*"), ("WATCH", "a"), ("GET", "a"), ("MULTI",), ("HGET", "h", "f"), ("EXEC",),
        ("INCRBY", "a"),
    ]  # fmt: skip
    assert double.server.requests == 9


@pytest.mark.feature("store-test-double")
def test_the_hook_of_commands_alone_leaves_out_what_a_pipeline_executes(double: Any) -> None:
    alone: list[str] = []
    double.server.on_alone = lambda *command: alone.append(command[0])
    double.set("a", 1)
    double.pipeline().set("a", 2).get("a").execute()
    with double.pipeline() as pipe:
        pipe.watch("a")
        assert pipe.get("a") == "2"
        pipe.multi()
        pipe.set("a", 3).execute()
    assert alone == ["SET", "WATCH", "GET"] and double.server.requests == 5


@pytest.mark.feature("store-test-double")
def test_a_command_of_the_pipelines_can_be_wrapped_and_many_keys_set_at_once(
    double: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe_type = type(double.pipeline())
    read, seen = pipe_type.hgetall, list[str]()
    monkeypatch.setattr(pipe_type, "hgetall", lambda pipe, name: seen.append(name) or read(pipe, name))
    double.hset("h", "f", "v")
    assert double.pipeline().hgetall("h").execute() == [{"f": "v"}] and seen == ["h"]
    assert double.mset({f"k{number}": number for number in range(2500)}) and double.dbsize() == 2501


@pytest.mark.feature("store-test-double")
def test_the_hook_sees_a_script_and_a_command_it_fails_stores_nothing(double: Any) -> None:
    from scripts.inbox.record_step import Script, step

    seen: list[str] = []

    def refuse(name: str, *rest: Any) -> None:
        seen.append(name)
        if name in ("EVAL", "RPUSH"):
            raise StoreGone(f"{name} {rest[0]}")

    double.server.on_command = refuse
    with pytest.raises(StoreGone, match="EVAL return 1"):
        step(double, lambda commands: commands.set("a", 1), Script("return 1", ("a",)))
    pipe = double.pipeline().set("a", 1).rpush("b", 1)
    with pytest.raises(StoreGone, match="RPUSH b"):
        pipe.execute()
    double.server.on_command = None
    assert seen == ["EVAL", "MULTI", "SET", "RPUSH"] and len(pipe) == 0 and double.dbsize() == 0


@pytest.mark.feature("store-test-double")
def test_a_spy_on_a_method_nothing_calls_is_refused(double: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("eval", "execute_command"):
        with pytest.raises(NotImplementedError):
            setattr(double, name, print)
        with pytest.raises(NotImplementedError):
            monkeypatch.setattr(double.pipeline(), name, print)
        with pytest.raises(AttributeError):
            monkeypatch.setattr(type(double), name, print)
    for call in (lambda: double.eval("return 1", 0), lambda: double.acl_users(), lambda: double.pipeline().bitop):
        with pytest.raises(NotImplementedError):
            call()


@pytest.mark.feature("store-test-double")
def test_a_production_key_is_refused_and_recorded(double: Any) -> None:
    from tests import redis_key_guard

    before = len(redis_key_guard.written)
    with pytest.raises(redis_key_guard.ProductionKey):
        double.set("agenticore:planted", 1)
    with pytest.raises(redis_key_guard.ProductionKey):
        double.pipeline().hset("agenticore:planted", "f", 1).execute()
    caught = redis_key_guard.written[before:]
    del redis_key_guard.written[before:]
    assert caught == ["agenticore:planted"] * 2
    assert double.get("agenticore:planted") is None and double.hgetall("agenticore:planted") == {}


@pytest.mark.feature("store-test-double")
def test_the_double_can_be_subclassed_flushed_and_filled_and_answers_in_text_only(double: Any) -> None:
    from tests.store_double import StoreDouble

    class Counting(StoreDouble):
        reads = 0

        def get(self, name: str) -> Any:
            self.reads += 1
            store: Any = super()
            return store.get(name)

    counting = Counting(double.server)
    assert double.mset({"a": 1, "b": 2}) and counting.get("a") == "1" and counting.reads == 1
    assert double.dbsize() == 2 and double.flushdb() and counting.dbsize() == 0 and double.get("a") is None
    assert StoreDouble().get("b") is None and double.close() is None
    with pytest.raises(ValueError, match="answers in text"):
        StoreDouble(decode_responses=False)


@pytest.mark.feature("store-test-double")
def test_importing_the_double_loads_no_redis_before_a_test_uses_it() -> None:
    """The suite speed checks refuse a test module that loads redis as it is imported."""
    script = """
import sys

from tests.store_double import StoreDouble, StoreServer

loaded = "redis" in sys.modules
double = StoreDouble(StoreServer())
double.set("a", "1")
print(loaded, "redis" in sys.modules, double.get("a"), isinstance(double, StoreDouble), isinstance("a", StoreDouble))
"""
    found = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True)
    assert found.stdout.split() == ["False", "False", "1", "True", "False"], found.stderr


@pytest.mark.feature("store-test-double")
def test_a_dump_changes_with_the_value_of_a_key_and_with_nothing_else(double: Any) -> None:
    from tests.store_double import StoreDouble

    double.hset("h", mapping={"a": 1, "b": 2})
    double.zadd("z", {"m": 1})
    double.xadd("x", {"f": "v"}, id="1-0")
    double.sadd("s", "a", "b")
    dumped = {key: double.dump(key) for key in double.keys("*")}
    double.hset("h", "a", 1)
    double.expire("s", 60)
    double.zadd("z", {"m": 2})
    assert len({*dumped.values()}) == 4 and double.dump("none") is None
    assert [key for key in sorted(dumped) if double.dump(key) != dumped[key]] == ["z"]
    other = StoreDouble()
    other.sadd("s", "b", "a")
    assert other.dump("s") == dumped["s"]


@pytest.mark.feature("store-test-double")
def test_a_login_key_lives_beside_the_others_and_no_step_changes_both(double: Any) -> None:
    from scripts.events.record_names import LOGIN_ROOT

    login = f"{LOGIN_ROOT}:one"
    double.set(login, "held")
    double.set("a", 1)
    assert sorted(double.keys("*")) == sorted([login, "a"])
    with pytest.raises(StoreRefused, match="CROSSSLOT"):
        double.pipeline().set(login, 1).set("a", 2).execute()
    assert double.get("a") == "1" and double.flushall() and double.keys("*") == []


@pytest.mark.feature("store-test-double")
def test_a_file_rerun_on_nats_records_keeps_the_keys_of_the_double_there(url: str, tmp_path: Path) -> None:
    planted = tmp_path / "test_planted.py"
    planted.write_text(RERUN)
    hold(url, str(planted), tmp_path / "stored")
