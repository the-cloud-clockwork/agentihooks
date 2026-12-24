"""live_inputs threads the real tick time into preempt.reserved_lanes, not a placeholder."""

from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.hive import placement_waits
from scripts.swarm import capacity, preempt
from scripts.swarm.runtime import HerdrRuntime, plugins
from scripts.swarm.store import AUTO_SCALING, AgentRecord, RedisStore, SwarmConfig
from scripts.tick import quota_path
from tests.swarm.test_capacity import _store, account
from tests.swarm.test_tick import FakeLedger
from tests.swarm.test_urgent_lane_first import _ledger


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_live_inputs_reads_a_reserved_lane_from_preempt_at_the_given_time(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    ledger = FakeLedger([])
    monkeypatch.setattr(capacity, "accounts", lambda env, now, refresh=True: [])
    store.redis.sadd(store.key("sw", preempt.WAITING), "t3")
    store.redis.set(store.key("sw", preempt.EPISODE, "t3"), 1_000, px=preempt.ANSWER_MS)
    store.redis.set(store.key("sw", preempt.LANE, "t3"), "eng", px=preempt.ANSWER_MS)
    held = capacity.live_inputs("sw", store, ledger, {}, 1_000)
    expired = capacity.live_inputs("sw", store, ledger, {}, 1_000 + preempt.ANSWER_MS)
    assert held.reserved == frozenset({"eng"})
    assert expired.reserved == frozenset()


@pytest.mark.feature("swarm-preempt-seat-reserve")
def test_quota_capacity_reads_the_reservation_into_the_ceilings(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store()
    config = SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0, scaling=AUTO_SCALING)
    store.create(config)
    store.redis.sadd(store.key("sw", preempt.WAITING), "t3")
    store.redis.set(store.key("sw", preempt.EPISODE, "t3"), 1_000, px=preempt.ANSWER_MS)
    store.redis.set(store.key("sw", preempt.LANE, "t3"), "eng", px=preempt.ANSWER_MS)
    monkeypatch.setattr(capacity, "accounts", lambda env, now, refresh=True: [account(cap=3, sessions=1)])
    runtime = HerdrRuntime()
    agents = [AgentRecord("engineer@x-0001", "eng", "held", state="working")]
    capacity.feed_spent(runtime, store, 1_000)
    decision = runtime.quota_capacity(config, agents, 1.0, {"eng": 0, "ci": 0, "plan": 1})
    assert decision["autoscale"]["ceilings"] == {"plan": 0, "ci": 0, "eng": 1}


type Reader = Callable[[SwarmConfig, RedisStore, FakeLedger, HerdrRuntime], dict[str, int]]


def _previewed(config: SwarmConfig, store: RedisStore, ledger: FakeLedger, runtime: HerdrRuntime) -> dict[str, int]:
    inputs = capacity.live_inputs("sw", store, ledger, {}, 1_000)
    _, decision = capacity.autoscaled(config, inputs, capacity.tick_host(inputs))
    assert decision is not None
    return decision["ceilings"]


def _applied(config: SwarmConfig, store: RedisStore, ledger: FakeLedger, runtime: HerdrRuntime) -> dict[str, int]:
    capacity.apply("sw", config, store, ledger, runtime, 1_000)
    return capacity.read(store, "sw")["autoscale"]["ceilings"]


def _gathered(config: SwarmConfig, store: RedisStore, ledger: FakeLedger, runtime: HerdrRuntime) -> dict[str, int]:
    found = quota_path.gather("sw", config, store, ledger, runtime, 1_000)
    return found["details"]["autoscale"]["ceilings"]


@pytest.mark.feature("swarm-preempt-seat-reserve")
@pytest.mark.parametrize("read", [_previewed, _applied, _gathered], ids=["preview", "tick apply", "tick snapshot"])
@pytest.mark.parametrize(
    ("reserved", "ceilings"),
    [(True, {"plan": 0, "ci": 0, "eng": 1}), (False, {"plan": 0, "ci": 1, "eng": 1})],
    ids=["reserved", "nothing reserved"],
)
def test_the_live_tick_holds_the_free_seat_of_a_refused_urgent_task_as_the_preview_does(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, read: Reader, reserved: bool, ceilings: dict[str, int]
) -> None:
    store = _store()
    config = SwarmConfig("sw", "/repo", max_eng=2, max_ci=1, max_plan=0, scaling=AUTO_SCALING)
    store.create(config)
    store.put_agent("sw", AgentRecord("engineer@x-0001", "eng", "held", state="working"))
    ledger = _ledger(
        [
            {"id": "held", "state": "claimed", "claimed_by": "engineer@x-0001"},
            {"id": "fix", "rank": "urgent"},
            {"id": "check", "lane": "ci"},
        ]
    )
    placement_waits.observe(store, "sw", "eng", "fix", "no hive for eng has room", 1_000)
    if reserved:
        store.redis.sadd(store.key("sw", preempt.WAITING), "fix")
        store.redis.set(store.key("sw", preempt.EPISODE, "fix"), 1_000, px=preempt.ANSWER_MS)
        store.redis.set(store.key("sw", preempt.LANE, "fix"), "eng", px=preempt.ANSWER_MS)
    monkeypatch.setattr(capacity, "accounts", lambda env, now, refresh=True: [account(cap=2, sessions=1)])
    monkeypatch.setattr(capacity.host_budget, "read_host", lambda: None)
    monkeypatch.setattr(plugins, "claude_only", lambda profile: False)
    runtime = HerdrRuntime(home=tmp_path)
    monkeypatch.setattr(runtime, "host", lambda: None)
    assert read(config, store, ledger, runtime) == ceilings
