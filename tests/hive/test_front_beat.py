"""The beat of the hive that runs the front door renews its lease: first in the store, then in a file on this machine."""

import json
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import daemon, front_beat, headroom, orders, pod_owner, registry
from scripts.storage.errors import StoreGone
from scripts.swarm import seat_fence
from scripts.swarm.store import PREFIX, RedisStore
from scripts.swarm_v2 import lease_file, stand_in
from tests.swarm.test_master_hive_failover import NOW, hive, seated
from tests.swarm.test_tick import store  # noqa: F401

pytestmark = pytest.mark.unit

RENEW, PUBLISH_HEADROOM = front_beat.renew, daemon.publish_headroom
SECOND = stand_in.Candidate("master-2@sw", "spare")


@pytest.fixture
def home(store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> SimpleNamespace:  # noqa: F811
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    now = [500.0]
    monkeypatch.setattr(lease_file, "clock", lambda: now[0])
    monkeypatch.setattr(lease_file, "boot", lambda: "boot")
    hive(store, "root")
    hive(store, "spare")
    return SimpleNamespace(now=now, redis=store.redis, store=store)


@pytest.mark.feature("front-door-lease")
def test_the_hive_of_the_front_door_holds_the_lease_in_the_store_and_on_disk(home: SimpleNamespace) -> None:
    seated(home.store, on="root")
    RENEW(home.redis, "root")
    assert lease_file.read("sw") == lease_file.Lease(0, "master@sw", "boot", 500.0, 240)
    assert stand_in.leased_by(home.redis, "sw") == "root"
    assert 0 < home.redis.ttl(f"{PREFIX}:sw:front-door-lease") <= 240


@pytest.mark.feature("front-door-lease")
def test_a_replaced_front_door_gets_no_store_or_disk_lease_from_its_returning_hive(home: SimpleNamespace) -> None:
    front = seated(home.store, on="root")
    RENEW(home.redis, "root")
    expired = lease_file.read("sw")
    home.now[0] += 241
    home.redis.delete(f"{PREFIX}:sw:front-door-lease")
    seat_fence.mark(home.redis, "sw", front.name, NOW)

    RENEW(home.redis, "root")

    assert stand_in.leased_by(home.redis, "sw") == ""
    assert lease_file.read("sw") == expired
    assert not stand_in.may_act_here("sw").may


@pytest.mark.parametrize("seat", ["master", "master-2"])
@pytest.mark.feature("front-door-lease")
def test_a_hive_that_does_not_run_the_front_door_holds_nothing(home: SimpleNamespace, seat: str) -> None:
    seated(home.store, seat, on="spare" if seat == "master" else "root")
    RENEW(home.redis, "root")
    assert lease_file.read("sw") is None
    assert stand_in.leased_by(home.redis, "sw") == ""


@pytest.mark.feature("front-door-lease")
def test_a_front_door_on_a_live_sibling_pod_is_that_pods_to_renew(
    home: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seated(home.store, on="root", member="pod-b")
    monkeypatch.setattr(pod_owner, "siblings", lambda redis, hive: {"pod-b"})
    RENEW(home.redis, "root")
    assert lease_file.read("sw") is None
    monkeypatch.setattr(pod_owner, "siblings", lambda redis, hive: set[str]())
    RENEW(home.redis, "root")
    assert lease_file.read("sw")


@pytest.mark.feature("front-door-lease")
def test_the_clock_is_read_before_the_store_is_asked_and_the_file_waits_for_its_answer(
    home: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seated(home.store, on="root")
    real = stand_in.renew_lease

    def slow(*args: Any) -> tuple[int, str]:
        assert lease_file.read("sw") is None
        home.now[0] += 9
        return real(*args)

    monkeypatch.setattr(stand_in, "renew_lease", slow)
    RENEW(home.redis, "root")
    kept = lease_file.read("sw")
    assert kept and kept.renewed_at == 500.0


@pytest.mark.feature("front-door-lease")
def test_a_renewal_the_store_did_not_confirm_leaves_the_file_as_it_was(
    home: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seated(home.store, on="root")
    RENEW(home.redis, "root")
    before = lease_file.read("sw")

    def gone(*args: Any) -> tuple[int, str]:
        raise StoreGone("gone")

    monkeypatch.setattr(stand_in, "renew_lease", gone)
    home.now[0] += 10
    with pytest.raises(StoreGone):
        RENEW(home.redis, "root")
    assert lease_file.read("sw") == before


@pytest.mark.feature("front-door-lease")
def test_no_lease_is_renewed_while_another_seat_acts_and_the_file_names_it(home: SimpleNamespace) -> None:
    seated(home.store, on="root")
    stand_in.open_record(home.redis, "sw", 0, SECOND, "root", "root is silent", NOW)
    RENEW(home.redis, "root")
    assert stand_in.leased_by(home.redis, "sw") == ""
    kept = lease_file.read("sw")
    assert kept and (kept.acting, kept.epoch) == (SECOND.seat, 1)


@pytest.mark.feature("front-door-give-back")
def test_the_home_hive_marks_its_first_and_last_beat_of_an_open_record_only(
    home: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    at = [100.0]
    monkeypatch.setattr(stand_in, "time", SimpleNamespace(time=lambda: at[0]))
    kept = f"{PREFIX}:sw:front-door-home"
    seated(home.store, on="root")
    RENEW(home.redis, "root")
    assert home.redis.get(kept) is None
    stand_in.open_record(home.redis, "sw", 0, SECOND, "root", "root is silent", NOW)
    for at[0] in (100.0, 115.0, 130.0):
        RENEW(home.redis, "root")
    assert json.loads(home.redis.get(kept)) == {"opened_at": NOW, "first": 100_000, "last": 130_000}
    assert 0 < home.redis.ttl(kept) <= 240
    stand_in.renew_lease(home.redis, "sw", "third", 240)
    assert json.loads(home.redis.get(kept))["last"] == 130_000
    stand_in.close_record(home.redis, "sw", 1, NOW + 1)
    stand_in.open_record(home.redis, "sw", 2, SECOND, "root", "root is silent", NOW + 2)
    RENEW(home.redis, "root")
    assert json.loads(home.redis.get(kept)) == {"opened_at": NOW + 2, "first": 130_000, "last": 130_000}


@pytest.mark.feature("front-door-lease")
def test_the_margin_outlasts_one_beat_and_the_least_grace_keeps_a_beating_hive_leased() -> None:
    beats = (registry.BEAT_SECONDS, daemon.HEADROOM_SECONDS + daemon.WAKE_SLACK_S)
    assert lease_file.MARGIN_S > max(beats)
    assert lease_file.lasts_s(lease_file.LEAST_GRACE_S) * 1000 >= registry.LIVE_MS


@pytest.mark.parametrize("failure", [None, StoreGone("gone"), OSError("disk full")])
@pytest.mark.feature("front-door-lease")
def test_the_lease_follows_the_heartbeat_and_its_failure_never_stops_the_beat(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: Exception | None
) -> None:
    stop, done = threading.Event(), list[str]()

    def renew(redis: Any, hive: str) -> None:
        done.append(f"lease {hive}")
        if failure:
            raise failure

    def presence(redis: Any, hive: str, now_ms: int) -> None:
        done.append("presence")
        if done.count("presence") == 2:
            stop.set()

    monkeypatch.setattr(daemon, "scheduled_wait", lambda seconds, timeout: None)
    monkeypatch.setattr(headroom, "publish", lambda redis, hive, now_ms: None)
    monkeypatch.setattr(registry, "touch", lambda redis, hive, now_ms: done.append("touch"))
    monkeypatch.setattr(orders, "alive", lambda redis, hive: None)
    monkeypatch.setattr(front_beat, "renew", renew)
    monkeypatch.setattr(daemon, "emit_presence", presence)
    PUBLISH_HEADROOM(SimpleNamespace(), SimpleNamespace(), "root", stop)  # pyright: ignore[reportArgumentType]
    assert done == ["touch", "lease root", "presence"] * 2
    assert ("front door lease" in capsys.readouterr().err) is (failure is not None)


@pytest.mark.feature("front-door-lease")
def test_a_beat_that_did_not_reach_the_store_renews_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    stop, renewed = threading.Event(), list[str]()

    def touch(redis: Any, hive: str, now_ms: int) -> None:
        stop.set()
        raise StoreGone("gone")

    monkeypatch.setattr(daemon, "scheduled_wait", lambda seconds, timeout: None)
    monkeypatch.setattr(headroom, "publish", lambda redis, hive, now_ms: None)
    monkeypatch.setattr(registry, "touch", touch)
    monkeypatch.setattr(front_beat, "renew", lambda redis, hive: renewed.append(hive))
    PUBLISH_HEADROOM(SimpleNamespace(), SimpleNamespace(), "root", stop)  # pyright: ignore[reportArgumentType]
    assert renewed == []
