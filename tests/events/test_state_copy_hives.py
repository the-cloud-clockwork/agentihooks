import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events import nats, state, state_copy
from scripts.events.config import BusConfig
from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth, hive_state, registry
from scripts.routing import reservation

from . import nats_server

pytestmark = pytest.mark.unit

LOGINS = hive_state.CREDENTIALS
MEMBER = "0123456789abcdef"
LEFT_OUT = "heartbeat_at, beat_at, link_rtt_ms, link_slow_beats and members.*.heartbeat_at"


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
def switched(url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    opened: list[Any] = []

    def switch(*buckets: str) -> None:
        bus = nats.open_bus(BusConfig(backend="nats", url=url, provision=False))
        opened.append(bus)
        monkeypatch.setenv(state.BUS_BUCKETS_ENV, ",".join(buckets))
        monkeypatch.setattr(hive_state, "_OPENED", {bucket: bus.state(bucket, fleet=True) for bucket in buckets})

    yield switch
    for bus in opened:
        bus.close()


def _member(redis: Any, member_id: str, credential: str) -> None:
    store = hive_state.credentials(redis, auth.PREFIX)
    digest = auth._digest(credential)  # pyright: ignore[reportPrivateUsage]
    hive_state.amend(store, f"member.{member_id}", lambda _: {"name": "box", "ledger": digest, "agents": {}})
    hive_state.amend(store, f"ledger.{digest}", lambda _: member_id)
    hive_state.amend(store, f"holder.{member_id}", lambda _: digest)


def _delete(redis: Any, prefix: str) -> None:
    store = RedisStateStore(redis, "credentials", auth.PREFIX)
    for key in redis.hkeys(store.watch_key):
        if key.startswith(prefix):
            entry = store.get(key)
            assert entry is not None
            store.delete(key, entry.revision)


@pytest.mark.feature("fleet-state-copy")
def test_no_login_removed_revoked_or_expired_on_redis_is_accepted_after_the_switch(
    redis: Any,
    target: state_copy.NatsTarget,
    switched: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    kept, revoked = "kept-credential", "revoked-credential"
    _member(redis, MEMBER, kept)
    _member(redis, "f" * 16, revoked)
    kept_agent = auth.issue_agent(redis, MEMBER, "rig", "engineer")
    revoked_agent = auth.issue_agent(redis, "f" * 16, "rig", "engineer")
    kept_service = auth.issue_service(redis, "ledger-0")
    expired_service = auth.issue_service(redis, "ledger-2")
    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 0

    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + auth.SERVICE_TTL_S + 1)
    auth.keep_service(redis, kept_service)
    store = hive_state.credentials(redis, auth.PREFIX)
    hive_state.amend(store, f"ledger.{auth._digest(revoked)}", lambda _: None)  # pyright: ignore[reportPrivateUsage]
    capsys.readouterr()

    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 0
    assert state_copy.run([LOGINS], "verify", redis, target, {}) == 0
    switched(LOGINS)

    assert auth.controller(redis, kept_service)
    assert auth.ledger_member(redis, kept) == MEMBER
    assert auth.agent_member(redis, kept_agent, "rig", "engineer") == MEMBER
    assert not auth.controller(redis, expired_service)
    assert auth.ledger_member(redis, revoked) is None
    assert auth.agent_member(redis, revoked_agent, "rig", "engineer") is None


@pytest.mark.feature("fleet-state-copy")
@pytest.mark.parametrize("kind", ["agent", "service", "member"])
def test_a_login_only_nats_holds_stops_the_copy_which_names_its_kind_and_deletes_nothing(
    redis: Any, target: state_copy.NatsTarget, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    _member(redis, MEMBER, "credential")
    auth.issue_agent(redis, MEMBER, "rig", "ci")
    auth.issue_service(redis, "ledger-1")
    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 0
    held = target.entries(LOGINS)
    _delete(redis, f"{kind}.")
    _member(redis, "f" * 16, "newer")
    reason = f"{kind} 1 only in nats, so it holds logins Redis deleted or never had"
    capsys.readouterr()

    assert state_copy.run([LOGINS], "count", redis, target, {}) == 0
    assert f"(--apply refuses: {reason})" in capsys.readouterr().out
    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 2
    refused = capsys.readouterr().err
    assert refused == f"state-copy: refused {LOGINS}: {reason}\n"
    assert target.entries(LOGINS) == held


@pytest.mark.feature("fleet-state-copy")
def test_a_controller_login_rotated_on_the_bus_before_a_way_back_is_not_revived_by_the_next_copy(
    redis: Any,
    target: state_copy.NatsTarget,
    switched: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old = auth.issue_controller(redis)
    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 0
    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 0
    switched(LOGINS)
    new = auth.issue_controller(redis)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "")

    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 2

    assert "the controller login differs" in capsys.readouterr().err
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, LOGINS)
    assert auth.controller(redis, new)
    assert not auth.controller(redis, old)


@pytest.mark.feature("fleet-state-copy")
def test_a_login_revoked_on_the_bus_before_a_way_back_is_not_revived_by_the_next_copy(
    redis: Any,
    target: state_copy.NatsTarget,
    switched: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    revoked = "revoked-credential"
    _member(redis, MEMBER, revoked)
    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 0
    ledger = f"ledger.{auth._digest(revoked)}"  # pyright: ignore[reportPrivateUsage]
    switched(LOGINS)
    hive_state.amend(hive_state.credentials(redis, auth.PREFIX), ledger, lambda _: None)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "")
    assert auth.ledger_member(redis, revoked) == MEMBER
    reason = "ledger 1 revoked in nats and live on Redis"
    capsys.readouterr()

    assert state_copy.run([LOGINS], "count", redis, target, {}) == 0
    assert f"(--apply refuses: {reason})" in capsys.readouterr().out
    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 2
    assert f"{LOGINS}: {reason}" in capsys.readouterr().err
    assert (target.entries(LOGINS) or {})[ledger] == b""

    hive_state.amend(hive_state.credentials(redis, auth.PREFIX), ledger, lambda _: None)
    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 0


@pytest.mark.feature("fleet-state-cutover")
def test_a_login_only_nats_holds_never_stops_a_cutover_whose_list_does_not_add_the_logins(
    redis: Any, target: state_copy.NatsTarget, capsys: pytest.CaptureFixture[str]
) -> None:
    _member(redis, MEMBER, "credential")
    RedisStateStore(redis, "routing").create("settings", b"{}")
    target.write(LOGINS, "service.gone", b"{}")
    every, switch = list(state.FLEET_BUCKETS), state.BUS_BUCKETS_ENV

    assert state_copy.cutover(every, redis, target, {switch: "routing"}, "") == 0
    assert f"{LOGINS}: not copied, this switch does not add it\n" in capsys.readouterr().out
    assert target.entries(LOGINS) == {"service.gone": b"{}"}
    assert state_copy.cutover(every, redis, target, {switch: "routing"}, "routing") == 0
    assert target.entries(LOGINS) == {"service.gone": b"{}"}
    capsys.readouterr()

    assert state_copy.cutover(every, redis, target, {switch: f"routing,{LOGINS}"}, "routing") == 2
    assert f"refused {LOGINS}: service 1 only in nats" in capsys.readouterr().err
    assert target.entries(LOGINS) == {"service.gone": b"{}"}


def _record(beat: int, **fields: Any) -> dict[str, Any]:
    members = {"box-1": {"heartbeat_at": beat, "draining": "no"}}
    link = {"link_rtt_ms": beat / 7, "link_slow_beats": beat}
    return {"id": "box", "heartbeat_at": beat, "beat_at": beat, **link, "members": members, **fields}


@pytest.mark.feature("fleet-state-copy")
@pytest.mark.parametrize(
    ("moved", "same"),
    [
        (_record(200), True),
        (_record(200, draining="yes"), False),
        (_record(200, members={"box-1": {"heartbeat_at": 200, "draining": "yes"}}), False),
        (_record(200, members={"box-2": {"heartbeat_at": 200, "draining": "no"}}), False),
        ({field: value for field, value in _record(200).items() if field != "beat_at"}, False),
        ({field: value for field, value in _record(200).items() if field != "heartbeat_at"}, False),
        (_record(100, link_rtt_ms=9), True),
        (_record(50), False),
        (None, False),
    ],
    ids=[
        "beat",
        "drain",
        "member-drain",
        "other-member",
        "lost-field",
        "lost-clock",
        "same-beat",
        "nats-ahead",
        "removed",
    ],
)
def test_verify_leaves_out_only_what_a_heartbeat_moves_in_a_hive_record_and_names_it(
    redis: Any,
    target: state_copy.NatsTarget,
    capsys: pytest.CaptureFixture[str],
    moved: dict[str, Any] | None,
    same: bool,
) -> None:
    store = RedisStateStore(redis, "hive-box")
    revision = store.create("box", json.dumps(_record(100)).encode())
    assert state_copy.run(["hives"], "apply", redis, target, {}) == 0
    store.update("box", b"" if moved is None else json.dumps(moved).encode(), revision)
    capsys.readouterr()

    assert state_copy.run(["hives"], "verify", redis, target, {}) == int(not same)

    counts = "redis keys 1, nats keys 1, missing 0, only in nats 0"
    expected = (
        f"hives: same; {counts}, differing 0; 1 moved only by a beat, left out {LEFT_OUT}\n"
        if same
        else f"hives: differs; {counts}, differing 1\n"
    )
    assert capsys.readouterr().out == expected


@pytest.mark.feature("fleet-state-copy")
@pytest.mark.parametrize(
    ("key", "changed", "same"),
    [
        ("service.a", {"digest": "one", "expires": 200}, True),
        ("service.a", {"digest": "two", "expires": 200}, False),
        ("service.a", {"digest": "one", "expires": 50}, False),
        ("member.a", {"digest": "one", "expires": 200}, False),
    ],
    ids=["renewed", "other-credential", "nats-later", "not-a-service"],
)
def test_verify_leaves_out_only_the_renewed_expiry_of_a_service_login(
    redis: Any,
    target: state_copy.NatsTarget,
    capsys: pytest.CaptureFixture[str],
    key: str,
    changed: dict[str, Any],
    same: bool,
) -> None:
    store = RedisStateStore(redis, "credentials", auth.PREFIX)
    revision = store.create(key, b'{"digest": "one", "expires": 100}')
    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 0
    store.update(key, json.dumps(changed).encode(), revision)
    capsys.readouterr()

    assert state_copy.run([LOGINS], "verify", redis, target, {}) == int(not same)
    assert ("1 moved only by a beat, left out expires of service logins" in capsys.readouterr().out) is same


@pytest.mark.feature("fleet-state-copy")
def test_launch_slots_count_the_sessions_of_the_hives_the_switched_store_lists(
    redis: Any, target: state_copy.NatsTarget, switched: Any
) -> None:
    now = int(time.time() * 1000)
    target.write("hives", hive_state.INDEX, b'["box"]')
    target.write("hives", "box", json.dumps(_record(now)).encode())
    RedisStateStore(redis, "hive-_index").create(hive_state.INDEX, b'["old"]')
    RedisStateStore(redis, "hive-old").create("old", json.dumps({"id": "old", "heartbeat_at": now}).encode())
    redis.sadd(hive_state.LEGACY_INDEX, "old")
    redis.set(f"{registry.key('box')}:sessions", json.dumps({"codex:one": 2}))
    redis.set(f"{registry.key('old')}:sessions", json.dumps({"codex:one": 5}))
    slots = reservation.LaunchSlots(redis)
    assert slots.reserve_reading("codex:one", "before", 5, 1000) == reservation.SlotReading(False, 5)

    switched("hives")

    assert slots.reserve_reading("codex:one", "after", 2, 1000) == reservation.SlotReading(False, 2)
