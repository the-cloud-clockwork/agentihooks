"""live_inputs threads the real tick time into preempt.reserved_lanes, not a placeholder."""

import pytest

from scripts.swarm import capacity, preempt
from scripts.swarm.store import SwarmConfig
from tests.swarm.test_tick import FakeLedger


def _store():
    import fakeredis

    from scripts.swarm.store import RedisStore

    return RedisStore(fakeredis.FakeRedis(decode_responses=True))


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
