import json
from collections.abc import Iterator
from pathlib import Path
from secrets import token_hex
from typing import Any

import pytest

from scripts.events import nats, state, state_back, state_copy
from scripts.events.config import BusConfig
from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth
from scripts.routing.settings import StateSettings
from scripts.swarm import name_state, naming, store

from . import nats_server

pytestmark = pytest.mark.unit

CODE, SLUG = "c0ffee", "rig"
LIVE = ",".join(state_back.STORES)
SWITCHED = {state.BUS_BUCKETS_ENV: LIVE}
SEQ = name_state.state_key("seq", CODE)


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "jetstream") as found:
        yield found


@pytest.fixture
def target(url: str) -> Iterator[state_copy.NatsTarget]:
    opened = state_copy.NatsTarget(BusConfig(backend="nats", url=url))
    yield opened
    opened.close()


@pytest.fixture
def redis() -> Any:
    import fakeredis

    return fakeredis.FakeRedis(decode_responses=True)


@pytest.fixture
def live(redis: Any, target: state_copy.NatsTarget, url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "")
    names = naming.NameRegistry(redis)
    names.adopt(SLUG, CODE, SLUG, "/rig")
    for lane in ("slave", "eng"):
        names.next(SLUG, lane, 1)
    names.adopt("old", "beef00", "old", "/old")
    StateSettings(RedisStateStore(redis, "routing")).set("claude-api-weight", 1, "master", 1.0)
    RedisStateStore(redis, "operator-words").create("names", b'["master"]')
    RedisStateStore(redis, "metrics-interval").create(SLUG, b"1000")
    RedisStateStore(redis, "fleet-checkpoint").create(SLUG, _rows(a=10, b=10))
    RedisStateStore(redis, "hive-box").create("box", b'{"on": "redis"}')
    RedisStateStore(redis, "credentials", auth.PREFIX).create("ledger.a", b'"redis"')
    assert state_copy.run([*state_back.STORES], "apply", redis, target, {}) == 0
    bus = nats.open_bus(BusConfig(backend="nats", url=url, provision=False))
    opened = {bucket: bus.state(bucket, fleet=True) for bucket in state_back.STORES}
    monkeypatch.setattr(name_state, "_OPENED", {"names": opened["names"]})
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, LIVE)
    yield opened
    bus.close()


def _rows(**expires: int) -> bytes:
    return json.dumps({name: {"checkpoint": name, "expires_at_ms": at} for name, at in expires.items()}).encode()


def _put(opened: Any, key: str, value: bytes) -> None:
    entry = opened.get(key)
    if entry is None:
        opened.create(key, value)
    else:
        opened.update(key, value, entry.revision)


def _redis(redis: Any, bucket: str) -> dict[str, bytes]:
    return state_copy.read_redis(redis, bucket).values


def _written(redis: Any) -> dict[str, Any]:
    return {key: redis.hgetall(key) for key in redis.scan_iter() if redis.type(key) == "hash"}


@pytest.mark.feature("fleet-state-back")
def test_what_was_written_on_nats_alone_reads_equal_on_redis_and_no_name_is_handed_out_twice(
    redis: Any,
    live: Any,
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    on_nats = naming.NameRegistry(None)
    first = naming.build("slave", CODE, 1)
    minted = on_nats.next(SLUG, "slave", 2)
    on_nats.retire(first, 5)
    on_nats.alias("slave-old", minted)
    on_nats.next(SLUG, "ci", 2)
    on_nats.release("old")
    StateSettings(live["routing"]).set("claude-api-weight", 7, "master", 2.0)
    _put(live["operator-words"], "names", b'["master", "planner"]')
    _put(live["operator-words"], "name.a", b'[{"at": 1, "words": "go"}]')
    _put(live["metrics-interval"], SLUG, b"2000")
    _put(live["fleet-checkpoint"], SLUG, _rows(a=20, c=5))
    held = {bucket: target.entries(bucket) for bucket in state_back.STORES}
    before = _written(redis)

    assert state_back.run("all", False, redis, target, {}) == 0
    counted = capsys.readouterr().out.splitlines()
    assert _written(redis) == before
    assert counted[3] == (
        "names: nats keys 11, redis keys 7, to write 7 keys (4 new, 1 counters), "
        "kept 0 changed on Redis alone, only on redis 0"
    )

    assert state_back.run("all", True, redis, target, SWITCHED) == 0
    assert all(line.endswith("; left to write 0") for line in capsys.readouterr().out.splitlines())
    for bucket in ("routing", "names", "operator-words", "metrics-interval"):
        assert _redis(redis, bucket) == held[bucket]
    assert _redis(redis, "fleet-checkpoint") == {SLUG: _rows(a=20, b=10, c=5)}
    assert {bucket: target.entries(bucket) for bucket in state_back.STORES} == held
    after = _written(redis)
    changed = {key for key in after if after[key] != before.get(key)}
    assert changed == {RedisStateStore(redis, bucket).watch_key for bucket in state_back.STORES}

    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "")
    back = naming.NameRegistry(redis)
    assert back.entry(first)["retired_at"] == 5
    assert back.resolve("slave-old") == minted == naming.build("slave", CODE, 2)
    assert StateSettings(RedisStateStore(redis, "routing")).get("claude-api-weight") == 7
    assert back.code_of("old") == ""
    assert back.next(SLUG, "slave", 3) == naming.build("slave", CODE, 3)
    assert back.next(SLUG, "ci", 3) == naming.build("ci", CODE, 2)


@pytest.mark.feature("fleet-state-back")
def test_a_change_made_on_redis_since_is_never_overwritten_and_no_counter_goes_down(
    redis: Any, live: Any, target: state_copy.NatsTarget, capsys: pytest.CaptureFixture[str]
) -> None:
    on_nats = naming.NameRegistry(None)
    slave, engineer = naming.build("slave", CODE, 1), naming.build("engineer", CODE, 1)
    on_nats.next(SLUG, "slave", 2)
    on_nats.note(slave, session_id="nats")
    on_nats.note(engineer, session_id="nats")
    names = RedisStateStore(redis, "names")
    _put(names, SEQ, b'{"slave": 1, "engineer": 9}')
    row = json.loads(_redis(redis, "names")[name_state.state_key("name", slave)])
    newer = json.dumps({**row, "session_id": "redis"}).encode()
    _put(names, name_state.state_key("name", slave), newer)
    StateSettings(live["routing"]).set("claude-api-weight", 7, "nats", 2.0)
    StateSettings(RedisStateStore(redis, "routing")).set("claude-api-weight", 9, "redis", 3.0)
    _put(live["operator-words"], "names", b'["master", "nats"]')
    _put(RedisStateStore(redis, "operator-words"), "names", b'["master", "redis"]')
    _put(live["metrics-interval"], SLUG, b"0")
    _put(live["fleet-checkpoint"], SLUG, _rows(a=20, b=5))

    for _ in range(2):
        assert state_back.run("all", True, redis, target, SWITCHED) == 1
        lines = capsys.readouterr().out.splitlines()
        assert "kept 1 changed on Redis alone" in lines[2] and lines[2].startswith("routing: ")
        assert "kept 1 changed on Redis alone" in lines[3] and lines[3].startswith("names: ")
        assert all(line.endswith("; left to write 0") for line in lines)

    found = _redis(redis, "names")
    assert json.loads(found[SEQ]) == {"slave": 2, "engineer": 9}
    assert found[name_state.state_key("name", slave)] == newer
    assert json.loads(found[name_state.state_key("name", engineer)])["session_id"] == "nats"
    assert StateSettings(RedisStateStore(redis, "routing")).get("claude-api-weight") == 9
    assert json.loads(_redis(redis, "operator-words")["names"]) == ["master", "redis", "nats"]
    assert _redis(redis, "metrics-interval") == {SLUG: b"1000"}
    assert _redis(redis, "fleet-checkpoint") == {SLUG: _rows(a=20, b=10)}


@pytest.mark.feature("fleet-state-back")
def test_a_key_redis_moved_while_the_copy_ran_is_left_alone_and_reported(
    redis: Any,
    live: Any,
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    StateSettings(live["routing"]).set("claude-api-weight", 7, "nats", 2.0)
    _put(live["operator-words"], "name.b", b"[]")
    planned = state_back.plan

    def moving(bucket: str, *rest: Any) -> state_back.Plan:
        found = planned(bucket, *rest)
        if found.writes:
            StateSettings(RedisStateStore(redis, "routing")).set("claude-api-weight", 9, "redis", 3.0)
            RedisStateStore(redis, "operator-words").create("name.b", b'["redis"]')
        return found

    monkeypatch.setattr(state_back, "plan", moving)
    assert state_back.run("routing", True, redis, target, SWITCHED) == 1

    line = capsys.readouterr().out
    assert "wrote 0 of 1 keys (0 new, 0 counters), kept 0 changed on Redis alone" in line
    assert StateSettings(RedisStateStore(redis, "routing")).get("claude-api-weight") == 9

    monkeypatch.setattr(state_back, "plan", planned)
    source = state_copy.Source({}, 0, 0)
    writes = {"name.b": b"[]", "name.c": b"[]"}
    assert state_back._write(redis, "operator-words", source, writes) == 1  # pyright: ignore[reportPrivateUsage]
    assert _redis(redis, "operator-words")["name.b"] == b'["redis"]'
    assert _redis(redis, "operator-words")["name.c"] == b"[]"


@pytest.mark.feature("fleet-state-back")
def test_an_apply_needs_the_store_on_the_switch_list_and_one_refused_store_does_not_stop_the_rest(
    redis: Any, live: Any, target: state_copy.NatsTarget, capsys: pytest.CaptureFixture[str]
) -> None:
    _put(live["operator-words"], "names", b'["nats"]')
    before = _written(redis)

    assert state_back.run("operator-words", True, redis, target, {state.BUS_BUCKETS_ENV: "names"}) == 2
    assert capsys.readouterr().err == (
        f"state-copy: refused operator-words: {state.BUS_BUCKETS_ENV} does not list it, so Redis is its current copy\n"
    )
    assert _written(redis) == before

    RedisStateStore(redis, "routing").create("odd.", b"{}")
    assert state_back.run("all", True, redis, target, SWITCHED) == 2
    said = capsys.readouterr()
    assert said.err == (
        "state-copy: refused routing: 1 keys have names NATS refuses, so the two sides cannot be compared\n"
    )
    assert len(said.out.splitlines()) == 4
    assert _redis(redis, "operator-words")["names"] == b'["nats"]'


@pytest.mark.feature("fleet-state-back")
def test_a_redis_value_nats_no_longer_keeps_is_kept_and_so_is_a_release_made_on_redis() -> None:
    def past() -> list[bytes]:
        return [b'"c0ffee"', b"", b"{}"]

    assert state_back.merged("routing", "settings", b"{}", b'{"a": 1}', past) == b'{"a": 1}'
    assert state_back.merged("routing", "settings", b'{"b": 1}', b'{"a": 1}', past) is None
    assert state_back.merged("names", "code-of.a", b"", b'"c0ffee"', past) is None


@pytest.mark.feature("fleet-state-back")
def test_a_compressed_older_value_is_recognised_and_a_paged_one_is_kept_and_reported(
    redis: Any, live: Any, target: state_copy.NatsTarget, capsys: pytest.CaptureFixture[str]
) -> None:
    older = {
        "name.packed": json.dumps("a" * 2_000_000).encode(),
        "name.paged": json.dumps(token_hex(1_500_000)).encode(),
    }
    for key, value in older.items():
        RedisStateStore(redis, "names").create(key, value)
        live["names"].create(key, value)
        _put(live["names"], key, b'"newer"')

    assert state_back.run("names", True, redis, target, SWITCHED) == 1

    assert "wrote 1 of 1 keys (0 new, 0 counters), kept 1 changed on Redis alone" in capsys.readouterr().out
    found = _redis(redis, "names")
    assert found["name.packed"] == b'"newer"'
    assert found["name.paged"] == older["name.paged"]


@pytest.mark.feature("fleet-state-back")
def test_a_malformed_switch_list_is_refused_with_its_reason(
    redis: Any, live: Any, target: state_copy.NatsTarget, capsys: pytest.CaptureFixture[str]
) -> None:
    assert state_back.run("names", True, redis, target, {state.BUS_BUCKETS_ENV: "names,fencing"}) == 2
    assert "state-copy: refused AGENTIHOOKS_STATE_BUS_BUCKETS cannot list fencing" in capsys.readouterr().err


@pytest.mark.feature("fleet-state-back")
def test_only_the_five_live_stores_are_copied_back_and_logins_and_hive_records_are_refused(
    redis: Any, live: Any, target: state_copy.NatsTarget, capsys: pytest.CaptureFixture[str]
) -> None:
    target.write("hives", "box", b'{"on": "nats"}')
    target.write("hive-credentials", "ledger.b", b'"nats"')
    before = _written(redis)

    for bucket in ("hives", "hive-credentials"):
        assert state_back.run(bucket, True, redis, target, SWITCHED) == 2
        assert capsys.readouterr().err == (
            f"state-copy: refused {bucket}: only metrics-interval, fleet-checkpoint, routing, names, operator-words "
            "are copied back\n"
        )
    assert state_back.run("all", True, redis, target, SWITCHED) == 0
    assert _written(redis) == before
    assert sorted(line.partition(":")[0] for line in capsys.readouterr().out.splitlines()) == sorted(state_back.STORES)


@pytest.mark.feature("fleet-state-back")
def test_the_command_counts_by_default_and_writes_only_with_apply(
    redis: Any, live: Any, url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    naming.NameRegistry(None).next(SLUG, "slave", 2)
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", url)

    assert state_copy.main(["names", "--back"]) == 0
    assert "names: nats keys 8, redis keys 7, to write 2 keys (1 new, 1 counters)" in capsys.readouterr().out
    assert json.loads(_redis(redis, "names")[SEQ])["slave"] == 1

    assert state_copy.main(["names", "--back", "--apply"]) == 0
    assert "wrote 2 of 2 keys" in capsys.readouterr().out
    assert json.loads(_redis(redis, "names")[SEQ])["slave"] == 2
    for other in (["--verify"], ["--cutover", "controller/controller"]):
        with pytest.raises(SystemExit):
            state_copy.main(["names", "--back", *other])


@pytest.mark.feature("fleet-state-back")
def test_an_apply_that_is_interrupted_has_raised_the_counters_first(redis: Any, live: Any) -> None:
    order: list[str] = []

    class Recording(RedisStateStore):
        def create(self, key: str, value: bytes) -> int:
            order.append(key)
            return super().create(key, value)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(state_back, "RedisStateStore", Recording)
        writes = {"name.new": b"{}", "alias.new": b"{}", "seq.new": b'{"slave": 1}'}
        state_back._write(redis, "names", state_copy.Source({}, 0, 0), writes)  # pyright: ignore[reportPrivateUsage]

    assert order == ["seq.new", "alias.new", "name.new"]
