import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from nats.errors import TimeoutError as BusTimeout

from scripts.events import nats, state, state_copy
from scripts.events.bus import StateConflict
from scripts.events.config import BusConfig
from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth, both_stores, hive_state, registry

from . import nats_server

pytestmark = pytest.mark.unit

RECORDS, LOGINS = hive_state.RECORDS, hive_state.CREDENTIALS
MEMBER, GONE = "0123456789abcdef", "f" * 16


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "jetstream") as found:
        yield found


@pytest.fixture
def redis() -> Any:
    import fakeredis

    return fakeredis.FakeRedis(decode_responses=True)


@pytest.fixture
def copies(url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    opened: dict[str, Any] = {bucket: bus.state(bucket, fleet=True) for bucket in both_stores.BUCKETS}
    monkeypatch.setattr(hive_state, "_OPENED", opened)
    monkeypatch.setattr(both_stores, "_PAUSED", {})
    monkeypatch.setenv(both_stores.BOTH_ENV, ",".join(both_stores.BUCKETS))
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "")
    yield opened
    bus.close()


@pytest.fixture
def target(url: str) -> Iterator[state_copy.NatsTarget]:
    opened = state_copy.NatsTarget(BusConfig(backend="nats", url=url))
    yield opened
    opened.close()


def _member(redis: Any, member_id: str, credential: str) -> str:
    store = hive_state.credentials(redis, auth.PREFIX)
    digest = auth._digest(credential)  # pyright: ignore[reportPrivateUsage]
    hive_state.amend(store, f"member.{member_id}", lambda _: {"name": "box", "ledger": digest, "agents": {}})
    hive_state.amend(store, f"ledger.{digest}", lambda _: member_id)
    hive_state.amend(store, f"holder.{member_id}", lambda _: digest)
    return f"ledger.{digest}"


def _same(redis: Any, target: state_copy.NatsTarget, bucket: str) -> bool:
    held = target.entries(bucket)
    return bool(held) and held == state_copy.read_redis(redis, bucket).values


class Down:
    def get(self, key: str) -> Any:
        raise BusTimeout


@pytest.mark.feature("hive-both-stores")
def test_every_login_write_revocation_and_sweep_reaches_both_stores_and_the_switch_moves_only_readers(
    redis: Any, copies: dict[str, Any], target: state_copy.NatsTarget, monkeypatch: pytest.MonkeyPatch
) -> None:
    _member(redis, MEMBER, "kept")
    revoked = _member(redis, GONE, "revoked")
    agent = auth.issue_agent(redis, MEMBER, "rig", "ci")
    old, service = auth.issue_controller(redis), auth.issue_service(redis, "ledger-0")
    lapsed = auth._service_key("ledger-1")  # pyright: ignore[reportPrivateUsage]
    auth.issue_service(redis, "ledger-1")
    store = hive_state.credentials(redis, auth.PREFIX)
    hive_state.amend(store, lapsed, lambda held: {**held, "expires": 1})
    auth.issue_service(redis, "ledger-2")
    assert lapsed not in (target.entries(LOGINS) or {})
    assert _same(redis, target, LOGINS)

    monkeypatch.setenv(state.BUS_BUCKETS_ENV, LOGINS)
    hive_state.amend(hive_state.credentials(redis, auth.PREFIX), revoked, lambda _: None)
    new = auth.issue_controller(redis)
    assert _same(redis, target, LOGINS)

    for readers in (LOGINS, "", LOGINS):
        monkeypatch.setenv(state.BUS_BUCKETS_ENV, readers)
        assert auth.ledger_member(redis, "kept") == MEMBER
        assert auth.agent_member(redis, agent, "rig", "ci") == MEMBER
        assert auth.controller(redis, new) and auth.controller(redis, service)
        assert auth.ledger_member(redis, "revoked") is None
        assert not auth.controller(redis, old)


@pytest.mark.feature("hive-both-stores")
def test_a_hive_beats_into_both_stores_whichever_one_its_readers_use(
    redis: Any, copies: dict[str, Any], target: state_copy.NatsTarget, monkeypatch: pytest.MonkeyPatch
) -> None:
    for beat, readers in ((1000, ""), (2000, RECORDS), (3000, "")):
        monkeypatch.setenv(state.BUS_BUCKETS_ENV, readers)
        registry.beat(redis, "box", {"heartbeat_at": beat})
        hive_state.indexed(redis, "box", True)
        assert _same(redis, target, RECORDS)
        for reader in ("", RECORDS):
            monkeypatch.setenv(state.BUS_BUCKETS_ENV, reader)
            assert [hive["heartbeat_at"] for hive in registry.hives(redis)] == [beat]
    assert redis.smembers(hive_state.LEGACY_INDEX) == {"box"}


@pytest.mark.feature("hive-both-stores")
@pytest.mark.parametrize("readers", ["", RECORDS])
def test_a_beat_stands_and_says_so_while_nats_is_down_and_the_settle_repairs_it(
    redis: Any,
    copies: dict[str, Any],
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    readers: str,
) -> None:
    registry.beat(redis, "box", {"heartbeat_at": 1000})
    working = copies[RECORDS]
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, readers)
    monkeypatch.setitem(copies, RECORDS, Down())

    registry.beat(redis, "box", {"heartbeat_at": 2000})

    assert "hives: a record write reached Redis but not NATS (TimeoutError)\n" in capsys.readouterr().err
    held = RedisStateStore(redis, "hive-box").get("box")
    assert held is not None and json.loads(held.value)["heartbeat_at"] == 2000
    monkeypatch.setitem(copies, RECORDS, working)
    found = target.entries(RECORDS) or {}
    assert json.loads(found["box"])["heartbeat_at"] == 1000
    counted = both_stores.fill(redis, RECORDS, found, working, False)
    assert counted == "hives: redis keys 1, nats keys 1, to settle 1, 0 of them deletes"
    assert not _same(redis, target, RECORDS)
    both_stores.fill(redis, RECORDS, found, working, True)
    assert _same(redis, target, RECORDS)


@pytest.mark.feature("hive-both-stores")
def test_a_login_write_nats_missed_is_raised_only_while_readers_look_it_up_there(
    redis: Any, copies: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(copies, LOGINS, Down())

    first = auth.issue_controller(redis)
    assert auth.controller(redis, first)
    second = auth.issue_controller(redis)
    assert capsys.readouterr().err.count("a controller write reached Redis but not NATS") == 2

    monkeypatch.setenv(state.BUS_BUCKETS_ENV, LOGINS)
    with pytest.raises(BusTimeout):
        auth.issue_controller(redis)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "")
    assert not auth.controller(redis, second)


@pytest.mark.feature("hive-both-stores")
@pytest.mark.parametrize("readers", ["", LOGINS])
def test_a_revocation_nats_missed_ends_the_redis_user_says_it_is_incomplete_and_a_second_run_finishes_it(
    redis: Any, copies: dict[str, Any], target: state_copy.NatsTarget, monkeypatch: pytest.MonkeyPatch, readers: str
) -> None:
    ledger = _member(redis, MEMBER, "credential")
    working = copies[LOGINS]
    dropped: list[str] = []

    def drop(_: Any, user: str) -> None:
        dropped.append(user)

    monkeypatch.setattr(auth.redis_acl, "drop", drop)
    monkeypatch.setattr(auth.redis_acl, "save", lambda *_: None)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, readers)
    monkeypatch.setitem(copies, LOGINS, Down())

    with pytest.raises(auth.HiveError, match=f"revoking {MEMBER} is incomplete"):
        auth.revoke(redis, MEMBER)
    assert dropped == [f"hive-{MEMBER}"]
    assert working.get(ledger).value == json.dumps(MEMBER).encode()

    monkeypatch.setitem(copies, LOGINS, working)
    assert not _same(redis, target, LOGINS)
    auth.revoke(redis, MEMBER)
    assert working.get(ledger).value == b""
    assert auth.ledger_member(redis, "credential") is None
    assert _same(redis, target, LOGINS)


@pytest.mark.feature("hive-both-stores")
def test_a_write_decides_from_redis_even_when_nats_holds_an_older_login(
    redis: Any, copies: dict[str, Any], target: state_copy.NatsTarget, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _member(redis, MEMBER, "old")
    held = {key: value for key, value in (target.entries(LOGINS) or {}).items() if key != old}
    new = _member(redis, MEMBER, "new")
    for key, value in held.items():
        copies[LOGINS].update(key, value, copies[LOGINS].get(key).revision)
    assert not _same(redis, target, LOGINS)
    monkeypatch.setattr(auth.redis_acl, "drop", lambda *_: None)
    monkeypatch.setattr(auth.redis_acl, "save", lambda *_: None)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, LOGINS)

    token = auth.issue_agent(redis, MEMBER, "rig", "ci")
    assert auth.agent_member(redis, token, "rig", "ci") == MEMBER
    auth.revoke(redis, MEMBER)

    assert copies[LOGINS].get(new).value == b""
    assert auth.ledger_member(redis, "new") is None
    assert auth.agent_member(redis, token, "rig", "ci") is None


@pytest.mark.feature("hive-both-stores")
def test_an_older_value_never_lands_over_a_newer_one_when_two_writers_settle_one_key(
    redis: Any, copies: dict[str, Any], target: state_copy.NatsTarget
) -> None:
    source, copy = RedisStateStore(redis, "credentials", auth.PREFIX), copies[LOGINS]
    revision = source.create("ledger.a", b'"live"')
    both_stores.settle(source, copy, "ledger.a")
    source.update("ledger.a", b'"renamed"', revision)

    class Racing:
        def __init__(self) -> None:
            self.raced = False

        def get(self, key: str) -> Any:
            return copy.get(key)

        def update(self, key: str, value: bytes, revision: int) -> int:
            if not self.raced:
                self.raced = True
                entry = source.get(key)
                assert entry is not None
                source.update(key, b"", entry.revision)
                both_stores.settle(source, copy, key)
            return copy.update(key, value, revision)

    assert both_stores.settle(source, Racing(), "ledger.a") is False
    assert target.entries(LOGINS) == {"ledger.a": b""}


@pytest.mark.feature("hive-both-stores")
def test_the_first_fill_brings_nats_to_redis_deletes_included_and_never_empties_it_after_an_empty_redis(
    redis: Any, copies: dict[str, Any], target: state_copy.NatsTarget
) -> None:
    source = RedisStateStore(redis, "credentials", auth.PREFIX)
    source.create("ledger.a", b'"live"')
    copies[LOGINS].create("ledger.a", b'"old"')
    copies[LOGINS].create("service.gone", b"{}")
    held = target.entries(LOGINS) or {}

    assert both_stores.fill(redis, LOGINS, held, copies[LOGINS], False).endswith("to settle 2, 1 of them deletes")
    assert target.entries(LOGINS) == held
    assert both_stores.fill(redis, LOGINS, held, copies[LOGINS], True).endswith("settled 2, 1 of them deletes")
    assert _same(redis, target, LOGINS)
    copies[LOGINS].create("service.gone", b"{}")
    both_stores.settle(source, copies[LOGINS], "service.gone")
    assert _same(redis, target, LOGINS)

    redis.flushall()
    with pytest.raises(ValueError, match="its Redis store is empty, so NATS is not emptied after it"):
        both_stores.fill(redis, LOGINS, target.entries(LOGINS) or {}, copies[LOGINS], True)
    assert target.entries(LOGINS) == {"ledger.a": b'"live"'}


@pytest.mark.feature("hive-both-stores")
def test_a_nats_delete_at_an_old_revision_is_a_conflict_and_keeps_the_newer_value(copies: dict[str, Any]) -> None:
    first = copies[LOGINS].create("service.a", b"1")
    second = copies[LOGINS].update("service.a", b"2", first)

    with pytest.raises(StateConflict):
        copies[LOGINS].delete("service.a", first)
    assert copies[LOGINS].get("service.a").value == b"2"
    copies[LOGINS].delete("service.a", second)
    assert copies[LOGINS].get("service.a") is None


@pytest.mark.feature("hive-both-stores")
def test_writing_both_is_off_until_listed_and_refuses_another_store(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(both_stores.BOTH_ENV, raising=False)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "")
    assert type(hive_state.credentials(redis, auth.PREFIX)) is RedisStateStore
    assert type(hive_state.records(redis, "box")) is RedisStateStore
    with pytest.raises(ValueError, match="lists no bucket, so no store follows Redis"):
        both_stores.settle_all(redis, False)
    with pytest.raises(ValueError, match="cannot list routing"):
        both_stores.buckets({both_stores.BOTH_ENV: "hives,routing"})
    grant = {"id": "a", "ledger_credential": "b", "redis_url": "c"}
    assert both_stores.BOTH_ENV not in auth.env_text("https://hive", grant)
    listed = auth.env_text("https://hive", {**grant, "hive_write_both": "hives"})
    assert f"{both_stores.BOTH_ENV}=hives\n" in listed


@pytest.mark.feature("fleet-state-cutover")
def test_a_cutover_adds_logins_written_to_both_stores_by_checking_them_and_copying_nothing(
    redis: Any, copies: dict[str, Any], target: state_copy.NatsTarget, capsys: pytest.CaptureFixture[str]
) -> None:
    key = _member(redis, MEMBER, "kept")
    environ = {state.BUS_BUCKETS_ENV: LOGINS, both_stores.BOTH_ENV: LOGINS}

    assert state_copy.cutover([LOGINS], redis, target, environ, "") == 0
    assert f"{LOGINS}: same; redis keys 3, nats keys 3" in capsys.readouterr().out

    entry = copies[LOGINS].get(key)
    copies[LOGINS].update(key, b'"other"', entry.revision)
    assert state_copy.cutover([LOGINS], redis, target, environ, "") == 1
    assert f"{LOGINS}: differs" in capsys.readouterr().out
    assert copies[LOGINS].get(key).value == b'"other"'
