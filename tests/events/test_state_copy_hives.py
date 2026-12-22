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


REFUSED = (
    f"state-copy: refused {LOGINS}: a login is never copied, "
    "since a copy cannot tell a revoked or rotated one from a live one\n"
)


def _seed(redis: Any, target: state_copy.NatsTarget) -> dict[str, bytes]:
    RedisStateStore(redis, "credentials", auth.PREFIX).create("ledger.a", b'"redis"')
    RedisStateStore(redis, "routing").create("settings", b"{}")
    target.write(LOGINS, "ledger.a", b'"nats"')
    target.write(LOGINS, "service.b", b"{}")
    return target.entries(LOGINS) or {}


@pytest.mark.feature("fleet-state-copy")
def test_apply_never_writes_a_login_which_can_still_be_counted_and_verified(
    redis: Any, target: state_copy.NatsTarget, capsys: pytest.CaptureFixture[str]
) -> None:
    held = _seed(redis, target)

    assert state_copy.run([LOGINS], "apply", redis, target, {}) == 2
    assert capsys.readouterr().err == REFUSED
    assert target.entries(LOGINS) == held

    assert state_copy.run([LOGINS], "count", redis, target, {}) == 0
    assert "redis keys 1, bytes 7," in capsys.readouterr().out
    assert state_copy.run([LOGINS], "verify", redis, target, {}) == 1
    assert "missing 0, only in nats 1, differing 1" in capsys.readouterr().out


@pytest.mark.feature("fleet-state-cutover")
@pytest.mark.parametrize("store", ["all", "routing"])
def test_a_cutover_whose_list_adds_the_logins_is_refused_before_it_writes_anything(
    redis: Any, target: state_copy.NatsTarget, capsys: pytest.CaptureFixture[str], store: str
) -> None:
    held = _seed(redis, target)
    buckets: list[str] = [*state.FLEET_BUCKETS] if store == "all" else [store]

    listed = {state.BUS_BUCKETS_ENV: f"routing,{LOGINS}"}
    assert state_copy.cutover(buckets, redis, target, listed, "") == 2

    assert capsys.readouterr().err == REFUSED
    assert target.entries("routing") is None
    assert target.entries(LOGINS) == held


@pytest.mark.feature("fleet-state-cutover")
def test_a_cutover_whose_list_does_not_add_the_logins_succeeds_and_leaves_them_alone(
    redis: Any, target: state_copy.NatsTarget, capsys: pytest.CaptureFixture[str]
) -> None:
    held = _seed(redis, target)
    buckets: list[str] = [*state.FLEET_BUCKETS]

    assert state_copy.cutover(buckets, redis, target, {state.BUS_BUCKETS_ENV: "routing"}, "") == 0

    assert f"{LOGINS}: left alone, logins are never copied\n" in capsys.readouterr().out
    assert target.entries("routing") == {"settings": b"{}"}
    assert target.entries(LOGINS) == held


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
    target.write(LOGINS, key, b'{"digest": "one", "expires": 100}')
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
