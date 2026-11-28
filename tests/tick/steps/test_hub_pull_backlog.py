"""The hub pull backlog tick step keeps the hub pull request poll's health record for the swarm, and task events left
unhandled past the threshold are a hub pull backlog health finding."""

import json
from importlib import import_module
from typing import Any

import pytest

from scripts.events.bus import StateStore
from scripts.events.config import BACKEND_ENV, BusConfig
from scripts.events.memory import open_bus
from scripts.swarm import status
from scripts.swarm.health import hub_pulls, kept
from scripts.tick import registry
from tests.swarm.test_cli import env as env
from tests.swarm.test_spawn_stall import stalled as stalled

SLUG = "sw"
MINUTE = 60_000


@pytest.fixture
def store() -> Any:
    import fakeredis

    from scripts.swarm.store import RedisStore, SwarmConfig

    found = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    found.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    return found


def hub(record: dict[str, int] | None) -> StateStore:
    state = open_bus(BusConfig()).state(hub_pulls.BUCKET)
    if record is not None:
        state.create(hub_pulls.HEALTH, json.dumps(record).encode())
    return state


def kept_record(store: Any, record: dict[str, int], now_ms: int, environ: dict[str, str] | None = None) -> list[Any]:
    hub_pulls.observe(store, SLUG, hub(record), now_ms)
    return hub_pulls.findings(store, SLUG, now_ms, {} if environ is None else environ)


def step() -> Any:
    import_module("scripts.tick.steps.host")
    return {step.name: step for step in registry.steps()}["hub pull backlog"]


@pytest.mark.feature("hub-pulls-backlog-health")
def test_hub_pull_backlog() -> None:
    """The hub pull backlog step registers in group wrapper health on the slow lane with its feature and ports."""
    found = step()
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper health",
        "slow",
        "hub-pulls-backlog-health",
        frozenset(),
    )


@pytest.mark.feature("hub-pulls-backlog-health")
def test_the_step_keeps_the_hub_record_for_the_swarm(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    record = {"at": 5_000, "track_delay_ms": 0, "backlog": 2, "backlog_age_ms": 3_000}
    monkeypatch.setattr(hub_pulls, "hub_state", lambda: hub(record))
    assert step().call(None, {"box": {}, "store": store, "slug": SLUG}.__getitem__) == []
    assert kept.read(store, SLUG, hub_pulls.KEY)["record"] == record


@pytest.mark.feature("hub-pulls-backlog-health")
def test_the_step_reads_no_hub_on_the_in_process_bus(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BACKEND_ENV, raising=False)
    hub_pulls.hub_state.cache_clear()
    try:
        assert hub_pulls.hub_state() is None
        assert step().call(None, {"box": {}, "store": store, "slug": SLUG}.__getitem__) == []
    finally:
        hub_pulls.hub_state.cache_clear()
    assert kept.read(store, SLUG, hub_pulls.KEY) == {}


@pytest.mark.feature("hub-pulls-backlog-health")
def test_a_stalled_pulls_consumer_past_the_threshold_is_a_finding(store: Any) -> None:
    at = 20 * MINUTE
    [found] = kept_record(store, {"at": at, "track_delay_ms": 0, "backlog": 3, "backlog_age_ms": 11 * MINUTE}, at)
    assert (found.kind, found.subject, found.measure, found.threshold) == ("hub pull backlog", SLUG, 11, "10 minutes")
    assert found.summary == "the hub pull request poll holds 3 unhandled task events, the oldest 11 minutes old"
    assert found.evidence == ("the hub pulls consumer reported 3 unacknowledged task events 0 minutes ago",)
    assert found.evidence_identity == (9 * MINUTE,)


@pytest.mark.feature("hub-pulls-backlog-health")
@pytest.mark.parametrize(
    "record",
    [
        {"at": 20 * MINUTE, "track_delay_ms": 0, "backlog": 3, "backlog_age_ms": 10 * MINUTE - 1},
        {"at": 20 * MINUTE, "track_delay_ms": 0, "backlog": 0, "backlog_age_ms": 0},
        {"at": 20 * MINUTE, "track_delay_ms": 0},
        {},
    ],
    ids=["inside the threshold", "empty backlog", "record without a backlog", "empty record"],
)
def test_a_backlog_inside_the_threshold_or_empty_raises_nothing(store: Any, record: dict[str, int]) -> None:
    assert kept_record(store, record, 20 * MINUTE) == []


@pytest.mark.feature("hub-pulls-backlog-health")
def test_a_record_the_hub_stopped_writing_ages_its_backlog(store: Any) -> None:
    at = 20 * MINUTE
    hub_pulls.observe(store, SLUG, hub({"at": at, "track_delay_ms": 0, "backlog": 1, "backlog_age_ms": MINUTE}), at)
    assert hub_pulls.findings(store, SLUG, at + 9 * MINUTE - 1, {}) == []
    [found] = hub_pulls.findings(store, SLUG, at + 9 * MINUTE, {})
    assert (found.measure, found.evidence_identity) == (10, (19 * MINUTE,))
    assert found.evidence == ("the hub pulls consumer reported 1 unacknowledged task events 9 minutes ago",)


@pytest.mark.feature("hub-pulls-backlog-health")
def test_the_threshold_comes_from_the_health_setting(store: Any) -> None:
    assert [hub_pulls.threshold({hub_pulls.ENV: raw}) for raw in ("30", "0", "x", "")] == [30, 10, 10, 10]
    record = {"at": 40 * MINUTE, "track_delay_ms": 0, "backlog": 1, "backlog_age_ms": 29 * MINUTE}
    assert kept_record(store, record, 40 * MINUTE, {hub_pulls.ENV: "30"}) == []
    [found] = kept_record(store, {**record, "backlog_age_ms": 30 * MINUTE}, 40 * MINUTE, {hub_pulls.ENV: "30"})
    assert (found.measure, found.threshold) == (30, "30 minutes")


@pytest.mark.feature("hub-pulls-backlog-health")
def test_swarm_status_shows_the_hub_pull_backlog_finding(stalled: Any) -> None:
    store, ledger, _, clock, _ = stalled
    record = {"at": clock[0], "track_delay_ms": 0, "backlog": 4, "backlog_age_ms": 12 * MINUTE}
    hub_pulls.observe(store, "sw", hub(record), clock[0])
    rows = status.findings(store, "sw", store.config("sw"), ledger.tasks("sw"), [])
    (found,) = [row for row in rows if row["kind"] == "hub pull backlog"]
    assert (found["id"], found["subject"], found["threshold"]) == ("hub-pull-backlog/sw", "sw", "10 minutes")
    assert found["summary"] == "the hub pull request poll holds 4 unhandled task events, the oldest 12 minutes old"
