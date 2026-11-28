"""live_inputs threads the real tick time into preempt.reserved_lanes, not a placeholder."""

import pytest

from scripts.swarm import capacity, preempt
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import AUTO_SCALING, AgentRecord, SwarmConfig
from tests.swarm.test_capacity import _store, account
from tests.swarm.test_tick import FakeLedger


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
    decision = runtime.quota_capacity(config, agents, 1.0, {"eng": 0, "ci": 0, "plan": 1}, store=store)
    assert decision["autoscale"]["ceilings"] == {"plan": 0, "ci": 0, "eng": 1}
