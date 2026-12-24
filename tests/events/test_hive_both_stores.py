import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from nats.errors import TimeoutError as BusTimeout

from scripts.events import nats, state, state_copy
from scripts.events.bus import StateConflict
from scripts.events.config import BACKEND_ENV, BusConfig
from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth, both_stores, hive_state, registry

from . import nats_server

pytestmark = pytest.mark.unit

RECORDS, LOGINS = hive_state.RECORDS, hive_state.CREDENTIALS
MEMBER, GONE = "0123456789abcdef", "f" * 16
PUBLIC = "rediss://hive.example:6380/0"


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


class DownFor:
    def __init__(self, working: Any, *families: str) -> None:
        self.working = working
        self.families = families

    def __getattr__(self, name: str) -> Any:
        return getattr(self.working, name)

    def get(self, key: str) -> Any:
        if key.partition(".")[0] in self.families:
            raise BusTimeout
        return self.working.get(key)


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


class Silent:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def get(self, key: str) -> Any:
        self.asked.append(key)
        time.sleep(2)
        raise BusTimeout


@pytest.mark.wall_clock
@pytest.mark.feature("hive-both-stores")
def test_a_silent_nats_holds_a_join_a_login_and_a_beat_once_and_briefly_while_readers_use_redis(
    redis: Any,
    copies: dict[str, Any],
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    auth.issue_controller(redis)
    registry.beat(redis, "kept", {"heartbeat_at": 1000})
    working, silent = dict(copies), {bucket: Silent() for bucket in both_stores.BUCKETS}
    monkeypatch.setattr(both_stores, "FOLLOW_S", 0.5, raising=False)
    for bucket, copy in silent.items():
        monkeypatch.setitem(copies, bucket, copy)
    since = time.monotonic()

    grant = auth.mint(redis, "box", PUBLIC)
    member = grant["id"]
    token = auth.issue_agent(redis, member, "rig", "ci")
    for beat in (1000, 2000):
        registry.beat(redis, member, {"heartbeat_at": beat})

    assert time.monotonic() - since < 4
    assert (len(silent[LOGINS].asked), len(silent[RECORDS].asked)) == (1, 1)
    assert auth.refresh(redis, grant["ledger_credential"], PUBLIC)["id"] == member
    assert auth.agent_member(redis, token, "rig", "ci") == member
    assert {hive["id"]: hive["heartbeat_at"] for hive in registry.hives(redis)}[member] == 2000
    said = capsys.readouterr().err
    assert said.count("hive-credentials: a ") == 5
    assert said.count("hives: a record write reached Redis but not NATS") == 1
    for bucket, copy in working.items():
        assert not _same(redis, target, bucket)
        both_stores.fill(redis, bucket, target.entries(bucket) or {}, copy, True)
        assert _same(redis, target, bucket)


@pytest.mark.feature("hive-both-stores")
def test_a_nats_that_answers_slowly_is_left_out_after_one_slow_write_that_landed(
    redis: Any,
    copies: dict[str, Any],
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    working, asked = copies[LOGINS], set[str]()

    class Slow:
        def __getattr__(self, name: str) -> Any:
            return getattr(working, name)

        def get(self, key: str) -> Any:
            asked.add(key)
            time.sleep(0.2)
            return working.get(key)

    monkeypatch.setattr(both_stores, "SLOW_S", 0.1, raising=False)
    monkeypatch.setitem(copies, LOGINS, Slow())

    grant = auth.mint(redis, "box", PUBLIC)

    first = f"member.{grant['id']}"
    assert asked == {first}
    assert set(target.entries(LOGINS) or {}) == {first}
    assert auth.ledger_member(redis, grant["ledger_credential"]) == grant["id"]
    assert (
        capsys.readouterr().err.count("write reached Redis but not NATS (left out after a miss or a slow answer)") == 2
    )


@pytest.mark.feature("hive-both-stores")
def test_an_error_nobody_expected_from_nats_fails_no_write_while_readers_use_redis(
    redis: Any, copies: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Broken:
        def get(self, key: str) -> Any:
            raise AttributeError(key)

    for bucket in both_stores.BUCKETS:
        monkeypatch.setitem(copies, bucket, Broken())

    credential = auth.issue_controller(redis)
    registry.beat(redis, "box", {"heartbeat_at": 1000})

    assert auth.controller(redis, credential)
    assert capsys.readouterr().err.count("reached Redis but not NATS (AttributeError)") == 2


@pytest.mark.feature("hive-both-stores")
def test_a_process_without_a_nats_bus_says_that_a_login_missed_nats_and_keeps_no_store_of_its_own(
    redis: Any, copies: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: dict[str, Any] = {}
    monkeypatch.setattr(hive_state, "_OPENED", opened)
    monkeypatch.delenv(BACKEND_ENV, raising=False)

    auth.issue_controller(redis)

    assert "hive-credentials: a controller write reached Redis but not NATS (ValueError)" in capsys.readouterr().err
    assert opened == {}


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
    auth.settle_masters(redis, {auth.MASTERS_ENV: MEMBER})
    assert auth.masters(redis) == {MEMBER}
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "")
    assert not auth.controller(redis, second)


@pytest.mark.feature("hive-both-stores")
@pytest.mark.parametrize("accessor", ["", "accessor"])
@pytest.mark.parametrize("readers", ["", LOGINS])
def test_a_revocation_nats_missed_ends_the_redis_user_says_it_is_incomplete_and_a_second_run_finishes_it(
    redis: Any,
    copies: dict[str, Any],
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    readers: str,
    accessor: str,
) -> None:
    grant = auth.mint(redis, "box", PUBLIC, accessor)
    member, credential = grant["id"], grant["ledger_credential"]
    working, ended = copies[LOGINS], list[str]()
    users: list[list[str]] = []

    class Asked(Down):
        def get(self, key: str) -> Any:
            users.append(redis.acl_users())
            return super().get(key)

    def end(_: object, held: str) -> None:
        ended.append(held)

    monkeypatch.setattr(auth.openbao_kv, "revoke_accessor", end)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, readers)
    monkeypatch.setitem(copies, LOGINS, Asked())
    bao: Any = object()

    with pytest.raises(auth.HiveError, match=f"revoking {member} is incomplete"):
        auth.revoke(redis, member, bao)
    assert users == [["default"]]

    monkeypatch.setitem(copies, LOGINS, working)
    assert not _same(redis, target, LOGINS)
    with pytest.raises(auth.HiveError, match="the ledger credential belongs to no hive member"):
        auth.refresh(redis, credential, PUBLIC)
    assert redis.acl_users() == ["default"]

    auth.revoke(redis, member, bao)
    assert auth.ledger_member(redis, credential) is None
    assert _same(redis, target, LOGINS)
    assert ended == [accessor] * bool(accessor)


@pytest.mark.feature("hive-both-stores")
@pytest.mark.parametrize("readers", ["", LOGINS])
def test_a_revocation_that_only_missed_the_member_record_is_incomplete_until_a_second_run(
    redis: Any, copies: dict[str, Any], target: state_copy.NatsTarget, monkeypatch: pytest.MonkeyPatch, readers: str
) -> None:
    member = auth.mint(redis, "box", PUBLIC)["id"]
    working = copies[LOGINS]
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, readers)
    monkeypatch.setitem(copies, LOGINS, DownFor(working, "member"))

    for _ in range(2):
        with pytest.raises(auth.HiveError, match=f"revoking {member} is incomplete"):
            auth.revoke(redis, member)
    monkeypatch.setitem(copies, LOGINS, working)
    assert not _same(redis, target, LOGINS)

    auth.revoke(redis, member)
    assert _same(redis, target, LOGINS)
    with pytest.raises(auth.HiveError, match=f"no hive member {member}"):
        auth.revoke(redis, member)


@pytest.mark.feature("hive-both-stores")
@pytest.mark.parametrize("readers", ["", LOGINS])
def test_a_service_login_is_handed_out_when_nats_goes_away_after_the_login_landed(
    redis: Any, copies: dict[str, Any], target: state_copy.NatsTarget, monkeypatch: pytest.MonkeyPatch, readers: str
) -> None:
    auth.issue_service(redis, "ledger-0")
    store = hive_state.credentials(redis, auth.PREFIX)
    lapsed = auth._service_key("ledger-0")  # pyright: ignore[reportPrivateUsage]
    hive_state.amend(store, lapsed, lambda held: {**held, "expires": 1})
    working, kept = copies[LOGINS], auth._service_key("ledger-1")  # pyright: ignore[reportPrivateUsage]

    class Dying:
        def __getattr__(self, name: str) -> Any:
            return getattr(working, name)

        def get(self, key: str) -> Any:
            if key != kept:
                raise BusTimeout
            return working.get(key)

    monkeypatch.setenv(state.BUS_BUCKETS_ENV, readers)
    monkeypatch.setitem(copies, LOGINS, Dying())

    credential = auth.issue_service(redis, "ledger-1")

    assert auth.controller(redis, credential)
    monkeypatch.setitem(copies, LOGINS, working)
    assert not _same(redis, target, LOGINS)
    both_stores.fill(redis, LOGINS, target.entries(LOGINS) or {}, working, True)
    assert _same(redis, target, LOGINS)
    assert auth.controller(redis, credential)


@pytest.mark.feature("hive-both-stores")
def test_logins_kept_on_nats_alone_lose_their_lapsed_service_records_and_never_touch_redis(
    redis: Any, copies: dict[str, Any], target: state_copy.NatsTarget, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(both_stores.BOTH_ENV, "")
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, LOGINS)
    gone = auth._service_key("ledger-0")  # pyright: ignore[reportPrivateUsage]
    kept = [auth._service_key(name) for name in ("ledger-1", "ledger-2")]  # pyright: ignore[reportPrivateUsage]
    auth.issue_service(redis, "ledger-0")
    live = auth.issue_service(redis, "ledger-1")
    hive_state.amend(hive_state.credentials(redis, auth.PREFIX), gone, lambda held: {**held, "expires": 1})

    new = auth.issue_service(redis, "ledger-2")

    held = target.entries(LOGINS) or {}
    assert set(held) == {auth.SERVICES, *kept}
    assert json.loads(held[auth.SERVICES]) == sorted(kept)
    assert auth.controller(redis, live) and auth.controller(redis, new)
    assert redis.keys("*") == []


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

    auth.settle_masters(redis, {auth.MASTERS_ENV: MEMBER})
    listed = copies[LOGINS].get(auth.MASTERS)
    copies[LOGINS].update(auth.MASTERS, b"[]", listed.revision)
    assert auth.masters(redis) == {MEMBER}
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
    redis: Any,
    copies: dict[str, Any],
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(state_copy, "AGREE_PAUSE_S", 0)
    key = _member(redis, MEMBER, "kept")
    environ = {state.BUS_BUCKETS_ENV: LOGINS, both_stores.BOTH_ENV: LOGINS}

    assert state_copy.cutover([LOGINS], redis, target, environ, "") == 0
    assert f"{LOGINS}: same; redis keys 3, nats keys 3" in capsys.readouterr().out

    entry = copies[LOGINS].get(key)
    copies[LOGINS].update(key, b'"other"', entry.revision)
    assert state_copy.cutover([LOGINS], redis, target, environ, "") == 1
    assert f"{LOGINS}: differs" in capsys.readouterr().out
    assert copies[LOGINS].get(key).value == b'"other"'


BOTH = {both_stores.BOTH_ENV: f"{RECORDS},{LOGINS}"}
LISTED = {**BOTH, state.BUS_BUCKETS_ENV: f"{RECORDS},{LOGINS}"}


class Between:
    def __init__(self, target: state_copy.NatsTarget, write: Any, always: bool) -> None:
        self.target = target
        self.write = write
        self.always = always
        self.read: list[str] = []

    def entries(self, bucket: str) -> Any:
        if self.always or bucket not in self.read:
            self.write(len(self.read))
        self.read.append(bucket)
        return self.target.entries(bucket)


def _fleet(redis: Any) -> None:
    _member(redis, MEMBER, "kept")
    registry.beat(redis, "box", {"heartbeat_at": 1000})
    auth.issue_service(redis, "hub-0")


@pytest.mark.feature("fleet-state-cutover")
def test_a_beat_a_renewal_or_a_new_login_between_the_two_reads_never_stops_the_sync(
    redis: Any,
    copies: dict[str, Any],
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(state_copy, "AGREE_PAUSE_S", 0, raising=False)
    _fleet(redis)

    def busy(turn: int) -> None:
        registry.beat(redis, "box", {"heartbeat_at": 9000 + turn})
        auth.keep_service(redis, auth.issue_service(redis, f"ledger-{turn}"))
        auth.issue_agent(redis, MEMBER, "rig", f"ci-{turn}")

    racing: Any = Between(target, busy, False)
    assert state_copy.cutover([RECORDS, LOGINS], redis, racing, LISTED, "") == 0
    said = capsys.readouterr().out
    assert f"{RECORDS}: same; redis keys 1, nats keys 1, readings 2\n" in said
    assert f"{LOGINS}: same; " in said and said.endswith(", readings 2\n")


@pytest.mark.feature("fleet-state-cutover")
@pytest.mark.parametrize("bucket", [RECORDS, LOGINS])
def test_a_writer_that_reaches_redis_alone_stops_the_release_that_adds_the_store(
    redis: Any,
    copies: dict[str, Any],
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bucket: str,
) -> None:
    monkeypatch.setattr(state_copy, "AGREE_PAUSE_S", 0, raising=False)
    _fleet(redis)
    credential = auth.issue_service(redis, "ledger-0")
    monkeypatch.setenv(both_stores.BOTH_ENV, "")

    def behind(turn: int) -> None:
        registry.beat(redis, "box", {"heartbeat_at": 9000 + turn})
        auth.keep_service(redis, credential)

    behind(99)
    stale: Any = Between(target, behind, True)
    assert state_copy.cutover([bucket], redis, stale, {**BOTH, state.BUS_BUCKETS_ENV: bucket}, "") == 1
    assert f"{bucket}: differs; 1 keys never the same in 31 readings\n" in capsys.readouterr().out


@pytest.mark.feature("fleet-state-cutover")
@pytest.mark.parametrize(("missed", "code"), [(3, 0), (99, 1)])
def test_a_reading_nats_does_not_answer_counts_for_nothing_and_none_answered_stops_the_release(
    redis: Any,
    copies: dict[str, Any],
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missed: int,
    code: int,
) -> None:
    monkeypatch.setattr(state_copy, "AGREE_PAUSE_S", 0, raising=False)
    _fleet(redis)

    def silent(turn: int) -> None:
        if turn < missed:
            raise BusTimeout

    class Silent(Between):
        def entries(self, bucket: str) -> Any:
            self.read.append(bucket)
            self.write(len(self.read) - 1)
            return self.target.entries(bucket)

    flaky: Any = Silent(target, silent, True)
    listed = {**BOTH, state.BUS_BUCKETS_ENV: RECORDS}
    assert state_copy.cutover([RECORDS], redis, flaky, listed, "") == code
    said = "cannot be read; none of 31 readings was answered" if code else "same; redis keys 1, nats keys 1, readings 4"
    assert f"{RECORDS}: {said}\n" in capsys.readouterr().out


@pytest.mark.feature("fleet-state-cutover")
@pytest.mark.parametrize("live", ["", f"{RECORDS},{LOGINS}"], ids=["not-listed", "already-live"])
def test_a_release_that_adds_no_store_passes_the_hook_while_redis_and_nats_are_down(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], live: str
) -> None:
    from scripts.swarm import store
    from scripts.swarm_v2.kubernetes import client

    def unreachable(*_: object) -> Any:
        raise ConnectionError("nats: no server answered")

    def switched(*_: object) -> str:
        return live

    def in_cluster(environ: object) -> None:
        return None

    (tmp_path / "namespace").write_text("swarm\n")
    monkeypatch.setattr(client, "ACCOUNT", tmp_path)
    monkeypatch.setattr(client.KubeHttp, "in_cluster", staticmethod(in_cluster))
    monkeypatch.setattr(state_copy, "live_switch", switched)
    monkeypatch.setattr(state_copy, "NatsTarget", unreachable)
    monkeypatch.setattr(store, "redis_client", unreachable)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv(both_stores.BOTH_ENV, BOTH[both_stores.BOTH_ENV])
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, live)

    assert state_copy.main(["all", "--cutover", "controller/controller"]) == 0
    assert capsys.readouterr().out == f"state-copy: nothing to cut over; the live switch lists {live or 'no store'}\n"


@pytest.mark.feature("fleet-state-cutover")
@pytest.mark.parametrize("down", ["redis", "nats"])
def test_a_release_that_adds_the_stores_says_in_one_line_that_one_cannot_be_read(
    redis: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], down: str
) -> None:
    from nats.errors import NoServersError
    from redis.exceptions import ConnectionError as Unreachable

    from scripts.swarm import store
    from scripts.swarm_v2.kubernetes import client

    def opened() -> Any:
        if down == "redis":
            raise Unreachable("closed")
        return redis

    def unreachable(*_: object) -> Any:
        raise NoServersError

    def in_cluster(environ: object) -> None:
        return None

    def switched(*_: object) -> str:
        return ""

    (tmp_path / "namespace").write_text("swarm\n")
    monkeypatch.setattr(client, "ACCOUNT", tmp_path)
    monkeypatch.setattr(client.KubeHttp, "in_cluster", staticmethod(in_cluster))
    monkeypatch.setattr(state_copy, "live_switch", switched)
    monkeypatch.setattr(state_copy, "NatsTarget", unreachable)
    monkeypatch.setattr(store, "redis_client", opened)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    for name, value in LISTED.items():
        monkeypatch.setenv(name, value)

    assert state_copy.main(["all", "--cutover", "controller/controller"]) == 2
    kind = "redis ConnectionError" if down == "redis" else "nats NoServersError"
    said = capsys.readouterr()
    assert (said.out, said.err) == (
        "",
        f"state-copy: refused, a store cannot be read ({kind}); nothing is switched\n",
    )


@pytest.mark.feature("fleet-state-cutover")
@pytest.mark.parametrize("raw", ['{"revision": 1}', "[]", "secret-content", '{"value": 7}'])
@pytest.mark.parametrize(
    ("bucket", "key", "kind"), [(LOGINS, "ledger.secret-key", "ledger value"), (RECORDS, "box", "value")]
)
def test_a_malformed_redis_value_is_refused_by_its_kind_and_never_shown(
    redis: Any,
    target: state_copy.NatsTarget,
    capsys: pytest.CaptureFixture[str],
    bucket: str,
    key: str,
    kind: str,
    raw: str,
) -> None:
    records, logins = RedisStateStore(redis, "hive-box"), RedisStateStore(redis, "credentials", auth.PREFIX)
    held = logins if bucket == LOGINS else records
    redis.hset(held.watch_key, key, raw)

    assert state_copy.cutover([bucket], redis, target, {**BOTH, state.BUS_BUCKETS_ENV: bucket}, "") == 2
    said = capsys.readouterr()
    assert said.err == f"state-copy: refused {bucket}: cannot be read; Redis holds a malformed {kind}\n"
    assert "secret" not in said.out + said.err


@pytest.mark.feature("fleet-state-cutover")
def test_a_difference_names_only_the_readings_that_were_answered(
    redis: Any,
    copies: dict[str, Any],
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(state_copy, "AGREE_PAUSE_S", 0)
    _fleet(redis)
    copies[RECORDS].update("box", b"{}", copies[RECORDS].get("box").revision)

    def silent(turn: int) -> None:
        if turn < 3:
            raise BusTimeout

    class Silent(Between):
        def entries(self, bucket: str) -> Any:
            self.read.append(bucket)
            self.write(len(self.read) - 1)
            return self.target.entries(bucket)

    flaky: Any = Silent(target, silent, True)
    assert state_copy.cutover([RECORDS], redis, flaky, {**BOTH, state.BUS_BUCKETS_ENV: RECORDS}, "") == 1
    assert f"{RECORDS}: differs; 1 keys never the same in 28 readings\n" in capsys.readouterr().out


@pytest.mark.feature("fleet-state-cutover")
@pytest.mark.parametrize("wrote", [False, True])
def test_closing_never_raises_once_nats_is_gone(tmp_path: Path, wrote: bool) -> None:
    with nats_server.running(tmp_path / "gone") as found:
        opened = state_copy.NatsTarget(BusConfig(backend="nats", url=found))
        if wrote:
            opened.write(RECORDS, "box", b"{}")
        assert opened.entries(RECORDS) == ({"box": b"{}"} if wrote else None)
    opened.close()


@pytest.mark.feature("fleet-state-cutover")
def test_a_close_that_fails_is_named_and_closes_the_rest(url: str, capsys: pytest.CaptureFixture[str]) -> None:
    opened = state_copy.NatsTarget(BusConfig(backend="nats", url=url))
    client = opened._client  # pyright: ignore[reportPrivateUsage]

    class Broken:
        async def close(self) -> None:
            await client.close()
            raise BusTimeout

    broken: Any = Broken()
    opened._client = broken  # pyright: ignore[reportPrivateUsage]
    opened.close()
    assert client.is_closed
    assert capsys.readouterr().err == "state-copy: a NATS connection did not close cleanly (nats TimeoutError)\n"
