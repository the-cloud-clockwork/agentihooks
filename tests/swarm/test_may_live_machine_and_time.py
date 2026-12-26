"""seat_spawn.place_seat settles a failed launch from where it really went, not from a bare record with no hive,
and from the store's clock when it caught the exception, not the tick pass's own start time."""

import json
from dataclasses import replace
from typing import Any

import pytest

from scripts.storage.errors import StoreSilent
from scripts.swarm import lease, seat_spawn
from scripts.swarm.commands import hive_id
from scripts.swarm.store import MASTER, RedisStore, SwarmConfig
from scripts.swarm.tick import SpawnError
from tests.store_double import StoreDouble
from tests.swarm.test_tick import FakeRuntime

SLUG = "sw"
OTHER_HIVE = "m1"
PASS_START = 1_000
CALL_END = 2_000


@pytest.fixture
def store() -> RedisStore:
    result = RedisStore(StoreDouble())
    result.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    return result


@pytest.fixture(autouse=True)
def _call_ends_at(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fix the clock place_seat reads when it catches the spawn's exception, so a report's own observed_at can sit
    before, between or after it without depending on real wall time."""
    monkeypatch.setattr(lease, "now_ms", lambda store: CALL_END)


def _admits_then_raises(store: RedisStore, hive: str, error: Exception) -> Any:
    """A spawn stand-in for the real admission path: it writes the hive and host scripts.hive.launch.HiveLaunch.admit
    writes into the agents store before any later failure, as a hive placement's own StoreSilent would after it
    already opened the session, then raises."""

    def spawn(config: Any, lane: str, name: str, task: dict[str, Any]) -> None:
        current = next(agent for agent in store.agents(SLUG) if agent.name == name)
        store.start_execution(SLUG, replace(current, hive=hive, runtime_target={"host_id": hive}, state="working"))
        raise error

    return spawn


def _report(store: RedisStore, hive: str, observed_at: int, names: list[str]) -> None:
    from scripts.hive import reports

    store.redis.set(reports.key(hive), json.dumps({"names": names, "observed_at": observed_at}))


def _prepare(record: Any) -> dict[str, Any]:
    return {}


def _place(store: RedisStore, runtime: Any) -> seat_spawn.SeatFailed:
    with pytest.raises(seat_spawn.SeatFailed) as caught:
        seat_spawn.place_seat(
            SLUG, store.config(SLUG), store, runtime, seat_spawn.Seat(MASTER, "master"), PASS_START, _prepare
        )
    return caught.value


@pytest.mark.feature("may-live-machine-and-time")
def test_one_a_remote_session_with_no_report_since_the_launch_is_kept(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = FakeRuntime()
    monkeypatch.setattr(runtime, "spawn", _admits_then_raises(store, OTHER_HIVE, StoreSilent("nats did not answer")))
    failed = _place(store, runtime)
    assert failed.record.hive == OTHER_HIVE
    assert seat_spawn.may_live(store, SLUG, runtime, failed.record, failed.error, failed.spawned, failed.after_ms)


@pytest.mark.feature("may-live-machine-and-time")
def test_two_a_report_between_the_pass_start_and_the_call_end_that_leaves_it_out_is_kept(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = FakeRuntime()
    monkeypatch.setattr(runtime, "spawn", _admits_then_raises(store, OTHER_HIVE, StoreSilent("nats did not answer")))
    failed = _place(store, runtime)
    _report(store, OTHER_HIVE, PASS_START + (CALL_END - PASS_START) // 2, ["someone-else"])
    assert seat_spawn.may_live(store, SLUG, runtime, failed.record, failed.error, failed.spawned, failed.after_ms)


@pytest.mark.feature("may-live-machine-and-time")
def test_three_a_report_after_the_call_ended_that_leaves_it_out_is_dropped_and_retried(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = FakeRuntime()
    monkeypatch.setattr(runtime, "spawn", _admits_then_raises(store, OTHER_HIVE, StoreSilent("nats did not answer")))
    failed = _place(store, runtime)
    _report(store, OTHER_HIVE, CALL_END + 1, ["someone-else"])
    assert not seat_spawn.may_live(store, SLUG, runtime, failed.record, failed.error, failed.spawned, failed.after_ms)


@pytest.mark.feature("may-live-machine-and-time")
def test_four_the_hives_own_room_refusal_retries_at_once(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = FakeRuntime()
    refusal = SpawnError("no hive for master has room: not enough capacity", "unavailable")

    def spawn(config: Any, lane: str, name: str, task: dict[str, Any]) -> None:
        raise refusal

    monkeypatch.setattr(runtime, "spawn", spawn)
    failed = _place(store, runtime)
    assert seat_spawn.room_refused(failed.error)
    assert not failed.record.hive


@pytest.mark.feature("may-live-machine-and-time")
def test_five_a_launch_on_this_very_host_with_an_empty_process_list_is_dropped(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda *args, **kwargs: [])
    runtime = FakeRuntime()
    monkeypatch.setattr(runtime, "spawn", _admits_then_raises(store, hive_id(), StoreSilent("nats did not answer")))
    failed = _place(store, runtime)
    assert failed.record.hive == hive_id()
    assert not seat_spawn.may_live(store, SLUG, runtime, failed.record, failed.error, failed.spawned, failed.after_ms)
