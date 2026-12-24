"""Quota scaling mode: autoscale takes each subscription account's free seats from its paced weekly budget."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import launch_admission
from scripts.routing.slots import API
from scripts.swarm import capacity, cli, commands, quota_pace, quota_samples
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, scaling_refusal

NOW_MS = 1_000_000_000
NOW = NOW_MS / 1000
CONFIG = SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0)
DEMAND = {"eng": 20, "ci": 0, "plan": 0}


def _account(
    name: str, cap: int | None, sessions: int = 0, harness: str = "claude", kind: str = "subscription"
) -> capacity.Account:
    return capacity.Account(harness, name, "OPEN", sessions, 90.0, 60.0, cap, int(NOW) + 7200, kind=kind)


def _inputs(
    rows: list[capacity.Account],
    pace: dict[tuple[str, str], float | None] | None = None,
    previous: dict[str, Any] | None = None,
    live: int = 0,
) -> capacity.ScaleInputs:
    agents = [AgentRecord(f"e{n}", "eng", "") for n in range(live)]
    return capacity.ScaleInputs(
        rows, agents, DEMAND, lambda: None, previous or {}, now_ms=NOW_MS, pace=lambda: pace or {}
    )


def _paced_cap(account: capacity.Account, estimate: float | None, now: float) -> int | None:
    if account.cap is None or estimate is None:
        return account.cap
    return min(account.cap, int(estimate))


@pytest.fixture
def paced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota_pace, "paced_cap", _paced_cap)


def _without_pace(decision: dict[str, Any] | None) -> dict[str, Any]:
    assert decision is not None
    return {key: value for key, value in decision.items() if key != "pace"}


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_quota_targets_the_paced_sum_below_the_band_sum(paced: None) -> None:
    rows = [_account("a", 6), _account("b", 6)]
    _, quota = capacity.autoscaled(
        replace(CONFIG, scaling="quota"), _inputs(rows, {("claude", "a"): 2.0, ("claude", "b"): 1.0})
    )
    _, auto = capacity.autoscaled(replace(CONFIG, scaling="auto"), _inputs([_account("a", 2), _account("b", 1)]))
    _, band = capacity.autoscaled(replace(CONFIG, scaling="auto"), _inputs(rows))
    assert _without_pace(quota) == auto
    assert quota is not None and band is not None
    assert (quota["pending_raise"]["target"], band["pending_raise"]["target"]) == (3, 12)


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_quota_with_no_estimates_targets_what_auto_targets(paced: None) -> None:
    rows = [_account("a", 6, sessions=2), _account("cx", 4, harness="codex")]
    _, quota = capacity.autoscaled(replace(CONFIG, scaling="quota"), _inputs(rows))
    _, auto = capacity.autoscaled(replace(CONFIG, scaling="auto"), _inputs(rows))
    assert _without_pace(quota) == auto


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_a_lower_paced_budget_applies_at_once_and_keeps_every_live_agent(paced: None) -> None:
    previous = {
        "autoscale": {"ceilings": {"eng": 8, "ci": 0, "plan": 0}, "pending_raise": {"target": None, "ticks": 0}}
    }
    rows = [_account("a", 6, sessions=5)]
    config, decision = capacity.autoscaled(
        replace(CONFIG, scaling="quota"), _inputs(rows, {("claude", "a"): 5.0}, previous, live=5)
    )
    assert decision is not None
    assert decision["ceilings"]["eng"] == config.max_eng == 5
    assert decision["pending_raise"]["target"] is None


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_a_paced_raise_keeps_the_three_tick_delay(paced: None) -> None:
    rows = [_account("a", 6)]
    _, decision = capacity.autoscaled(replace(CONFIG, scaling="quota"), _inputs(rows, {("claude", "a"): 4.0}))
    assert decision is not None
    assert decision["ceilings"]["eng"] == 1
    assert decision["pending_raise"] == {"target": 4, "ticks": 1, "since": NOW_MS}
    assert decision["reason"].endswith("raise held at tick 1 of 3.")


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_max_agents_still_caps_a_quota_swarm(paced: None) -> None:
    previous = {
        "autoscale": {"ceilings": {"eng": 6, "ci": 0, "plan": 0}, "pending_raise": {"target": None, "ticks": 0}}
    }
    config, decision = capacity.autoscaled(
        replace(CONFIG, scaling="quota", max_agents=2), _inputs([_account("a", 12)], {("claude", "a"): 10.0}, previous)
    )
    assert decision is not None
    assert config.max_eng == decision["ceilings"]["eng"] == 2
    assert decision["reason"].endswith("ceiling 2 of 2.")


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_the_decision_names_the_paced_budget_burn_and_hours_to_reset(paced: None) -> None:
    rows = [_account("a", 6), _account("b", 6), _account("key", 9, kind=API)]
    _, decision = capacity.autoscaled(
        replace(CONFIG, scaling="quota"), _inputs(rows, {("claude", "a"): 2.0, ("claude", "b"): 1.0})
    )
    assert decision is not None
    assert decision["pace"] == {
        "claude": {"budget": 3, "burn": 1.5, "hours": 2.0},
        "codex": {"budget": 0, "burn": None, "hours": None},
    }


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_paced_caps_leave_api_accounts_untouched(paced: None) -> None:
    rows = [_account("a", 6), _account("key", 9, kind=API)]
    assert [row.cap for row in capacity.paced(rows, {("claude", "a"): 2.0, ("claude", "key"): 1.0}, NOW)] == [2, 9]


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_a_reserved_master_login_gives_a_quota_swarm_no_seat() -> None:
    held = replace(_account("a", 0), reserved="kept for the master", unreserved_cap=6)
    rows = capacity.paced([held], {("claude", "a"): 0.1}, NOW)
    assert rows == [held]
    assert capacity.quota_seats(rows, {}) == 0


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_pace_estimates_read_each_subscription_accounts_stored_samples(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    for observed in (0.0, 7200.0):
        sample = quota_samples.Sample(observed, 80.0, int(NOW) + 7200, 2)
        redis.rpush(quota_samples.key("claude", "a"), quota_samples.encode(sample))
    monkeypatch.setattr(quota_pace, "estimate", lambda samples: float(len(samples)))
    rows = [_account("a", 6), _account("b", 6), _account("key", 9, kind=API)]
    assert capacity.pace_estimates(redis, rows) == {("claude", "a"): 2.0, ("claude", "b"): 0.0}


def test_auto_scaling_never_reads_the_pace(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*_: object) -> None:
        raise AssertionError("auto scaling read the pace")

    monkeypatch.setattr(quota_pace, "paced_cap", refused)
    rows = [_account("a", 6)]
    inputs = replace(_inputs(rows), pace=refused)
    _, read = capacity.autoscaled(replace(CONFIG, scaling="auto"), inputs)
    _, plain = capacity.autoscaled(replace(CONFIG, scaling="auto"), _inputs(rows))
    assert read == plain
    assert read is not None and "pace" not in read


@pytest.mark.feature("swarm-quota-scaling-mode")
@pytest.mark.parametrize(("scaling", "cap"), [("auto", 5), ("quota", 5), ("manual", 1)])
def test_launch_admission_holds_the_lane_ceiling_of_an_automatic_swarm(scaling: str, cap: int) -> None:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    config = replace(CONFIG, scaling=scaling)
    store.create(config)
    store.redis.set(store.key("sw", "quota-capacity"), json.dumps({"configured": {"eng": 5}}))
    lane_cap = getattr(launch_admission, "_lane_cap")
    assert lane_cap(store, SimpleNamespace(slug="sw", lane="eng"), config) == cap


@pytest.mark.feature("swarm-quota-scaling-mode")
@pytest.mark.parametrize(("scaling", "eng"), [("auto", 5), ("quota", 5), ("manual", 1)])
def test_the_stored_decision_rules_the_caps_of_an_automatic_swarm(scaling: str, eng: int) -> None:
    ceilings = {"eng": 5, "ci": 0, "plan": 0}
    decision = {"effective": ceilings, "autoscale": {"ceilings": ceilings}}
    assert capacity.caps(decision, replace(CONFIG, scaling=scaling))["eng"] == eng


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_the_page_config_carries_the_ceilings_of_a_quota_swarm() -> None:
    ceilings = {"eng": 5, "ci": 1, "plan": 0}
    shown = commands.live_config(
        {"quota_capacity": {"autoscale": {"ceilings": ceilings}}}, replace(CONFIG, scaling="quota")
    )
    assert shown["lane_ceilings"] == ceilings


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_the_autoscale_preview_shows_quota_ceilings_as_in_force() -> None:
    decision = {
        "ceilings": {"eng": 5, "ci": 1, "plan": 0},
        "pending_raise": {"target": None, "ticks": 0},
        "host": {"room": 3, "reason": "load"},
        "reason": "Quota seats 3.",
    }
    assert cli.autoscale_lines(replace(CONFIG, scaling="quota"), decision) == [
        "scaling quota, ceilings eng 5, ci 1, plan 0",
        "host room 3: load",
        "Quota seats 3.",
    ]


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_the_store_accepts_quota_scaling() -> None:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(replace(CONFIG, scaling="quota"))
    assert scaling_refusal(store.config("sw")) is None
    assert store.config("sw").scaling == "quota"
