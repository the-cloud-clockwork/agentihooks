import re
from typing import Any

import pytest

from scripts.swarm import capacity
from scripts.swarm.autoscale import Decision, Demand, Review, calculate
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.swarm.test_capacity import _readings
from tests.swarm.test_cli import env as env
from tests.swarm.test_cli import run

MINUTE = 60_000


@pytest.mark.feature("swarm-autoscale")
def test_more_accounts_raise_the_ceiling_only_on_the_third_tick():
    live = {"plan": 0, "ci": 0, "eng": 2}
    previous = {
        "ceilings": {"plan": 0, "ci": 0, "eng": 4},
        "pending_raise": {"target": None, "ticks": 0},
        "reason": "",
    }
    decisions = []
    for n in range(3):
        previous = calculate(live, {"claude": 4, "codex": 2}, 10, {"eng": 100}, previous, now_ms=n * MINUTE)
        decisions.append(previous)
    assert [d["ceilings"] for d in decisions] == [
        {"plan": 0, "ci": 0, "eng": 4},
        {"plan": 0, "ci": 0, "eng": 4},
        {"plan": 0, "ci": 0, "eng": 6},
    ]
    assert [d["pending_raise"] for d in decisions] == [
        {"target": 8, "ticks": 1, "since": 0},
        {"target": 8, "ticks": 2, "since": 0},
        {"target": 8, "ticks": 3, "since": 0},
    ]


def test_lane_ceiling_preserves_live_agents_and_splits_ready_demand_in_order():
    decision = calculate(
        {"plan": 1, "ci": 2, "eng": 3},
        {"claude": 2, "codex": 2},
        10,
        {"plan": 2, "ci": 3, "eng": 4},
        {"ceilings": {"plan": 1, "ci": 2, "eng": 10}, "pending_raise": {"target": None, "ticks": 0}, "reason": ""},
        now_ms=0,
    )
    assert decision["ceilings"] == {"plan": 3, "ci": 3, "eng": 4}
    assert decision["pending_raise"] == {"target": None, "ticks": 0}


@pytest.mark.feature("swarm-autoscale")
def test_total_ceiling_is_at_most_fifty():
    assert SwarmConfig("sw", "/repo", 0, 0).max_agents == 50
    decision = calculate(
        {"plan": 1, "ci": 1, "eng": 46},
        {"claude": 30, "codex": 30},
        40,
        Demand({"eng": 100}, {}, (), SwarmConfig("sw", "/repo", 0, 0).max_agents),
        {"ceilings": {"plan": 1, "ci": 1, "eng": 48}, "pending_raise": {"target": None, "ticks": 0}, "reason": ""},
        now_ms=0,
    )
    assert decision["ceilings"] == {"plan": 1, "ci": 1, "eng": 48}
    assert decision["pending_raise"] == {"target": None, "ticks": 0}


@pytest.mark.feature("swarm-max-agents")
@pytest.mark.parametrize("max_agents", [6, 12, 80])
def test_max_agents_bounds_the_autoscale_total(max_agents: int) -> None:
    demand = Demand({"eng": 100, "ci": 100}, {}, (), max_agents)
    decision = calculate({"eng": 2}, {"claude": 100}, None, demand, now_ms=0)
    assert decision["reason"].split("; ")[2].endswith(f"of {min(max_agents, 102)}")
    assert sum(decision["ceilings"].values()) <= max_agents


@pytest.mark.feature("swarm-max-agents")
def test_autoscaled_bounds_the_total_by_the_swarm_max_agents() -> None:
    config = SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=5, max_agents=1)
    readings = {**_readings(), "host": {"load1": 0, "cpus": 8, "available_mb": 64000, "agents": 0}}
    _, decision = capacity.autoscaled(config, capacity.fixture_inputs(readings))
    assert decision is not None
    assert re.search(r"; ceiling \d+ of 1\b", decision["reason"])


@pytest.mark.feature("swarm-max-agents")
@pytest.mark.parametrize(
    ("seats", "host_room", "target"),
    [(100, None, 102), (100, 3, 5), (4, 10, 6), (0, 10, 2)],
    ids=["past fifty", "host room bounds", "quota bounds", "no free seat"],
)
def test_a_swarm_cap_of_zero_leaves_quota_and_host_room_to_bound_the_ceilings(
    seats: int, host_room: int | None, target: int
) -> None:
    capped, uncapped = (
        calculate(
            {"eng": 2},
            {"claude": seats},
            host_room,
            Demand({"eng": 100, "ci": 100}, {}, (), max_agents),
            now_ms=0,
        )
        for max_agents in (10_000, 0)
    )
    assert uncapped == capped
    assert uncapped["reason"].split("; ")[2].removesuffix(".").endswith(f" of {target}")


@pytest.mark.feature("swarm-max-agents")
def test_the_swarm_config_stores_max_agents_and_reads_fifty_when_unset() -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    assert store.config("sw").max_agents == 50
    assert store.update("sw", max_agents=12).max_agents == 12
    assert store.config("sw").max_agents == 12
    store.redis.hdel(store.key("sw", "config"), "max_agents")
    assert store.config("sw").max_agents == 50


@pytest.mark.feature("swarm-max-agents")
def test_swarm_set_takes_max_agents(env: tuple[Any, ...]) -> None:
    saved = env[0]
    run("sw", "create", "--repo", "/repo")
    assert run("sw", "set", "max-agents=20") == 0
    assert saved.config("sw").max_agents == 20


def test_reason_names_quota_seats_host_room_and_the_held_raise():
    decision = calculate({"eng": 2}, {"claude": 4, "codex": 2}, 10, {"eng": 100}, now_ms=0)
    assert decision["reason"] == (
        "Quota seats 6 (claude 4, codex 2); host room 10; ceiling 3 of 8; raise held at tick 1 of 3."
    )


def test_a_raise_climbs_two_seats_each_tick_after_three_ticks_then_clears():
    previous = None
    decisions = []
    for n in range(6):
        previous = calculate({"eng": 2}, {"claude": 8}, 20, {"eng": 100}, previous, now_ms=n * MINUTE)
        decisions.append(previous)
    assert [sum(d["ceilings"].values()) for d in decisions] == [3, 3, 5, 7, 9, 10]
    assert [d["pending_raise"]["ticks"] for d in decisions] == [1, 2, 3, 3, 3, 0]
    assert decisions[-1]["pending_raise"] == {"target": None, "ticks": 0}
    assert decisions[-1]["reason"] == "Quota seats 8 (claude 8); host room 20; ceiling 10 of 10."


def test_a_quota_reset_waits_three_ticks_after_an_immediate_drain():
    live = {"plan": 1, "ci": 1, "eng": 2}
    previous = {
        "ceilings": {"plan": 1, "ci": 1, "eng": 8},
        "pending_raise": {"target": 16, "ticks": 2},
        "reason": "",
    }
    drained = calculate(live, {"claude": 0, "codex": 0}, 20, {"eng": 100}, previous, now_ms=0)
    assert drained["ceilings"] == live
    assert drained["pending_raise"] == {"target": None, "ticks": 0}
    assert drained["reason"] == "Quota seats 0 (claude 0, codex 0); host room 20; ceiling 4 of 4."
    decisions = []
    previous = drained
    for n in range(3):
        previous = calculate(live, {"claude": 2, "codex": 0}, 20, {"eng": 100}, previous, now_ms=n * MINUTE)
        decisions.append(previous)
    assert [d["ceilings"] for d in decisions] == [
        {"plan": 1, "ci": 1, "eng": 3},
        {"plan": 1, "ci": 1, "eng": 3},
        {"plan": 1, "ci": 1, "eng": 4},
    ]
    assert decisions[-1]["pending_raise"] == {"target": None, "ticks": 0}


@pytest.mark.feature("swarm-autoscale")
def test_host_room_caps_the_target_and_applies_a_lower_ceiling_at_once():
    decision = calculate(
        {"plan": 1, "ci": 1, "eng": 2},
        {"claude": 10, "codex": 10},
        1,
        {"eng": 100},
        {"ceilings": {"plan": 1, "ci": 1, "eng": 8}, "pending_raise": {"target": 20, "ticks": 2}, "reason": ""},
        now_ms=0,
    )
    assert decision["ceilings"] == {"plan": 1, "ci": 1, "eng": 3}
    assert decision["pending_raise"] == {"target": None, "ticks": 0}
    assert decision["reason"] == "Quota seats 20 (claude 10, codex 10); host room 1; ceiling 5 of 5."


def test_a_changed_target_keeps_counting_until_the_raise_is_interrupted():
    previous = calculate({"eng": 2}, {"claude": 6}, 10, {"eng": 100}, now_ms=0)
    previous = calculate({"eng": 2}, {"claude": 6}, 10, {"eng": 100}, previous, now_ms=MINUTE)
    changed = calculate({"eng": 2}, {"claude": 7}, 10, {"eng": 100}, previous, now_ms=2 * MINUTE)
    assert changed["ceilings"] == {"plan": 0, "ci": 0, "eng": 5}
    assert changed["pending_raise"] == {"target": 9, "ticks": 3, "since": 0}
    interrupted = calculate({"eng": 2}, {"claude": 0}, 10, {"eng": 100}, changed, now_ms=3 * MINUTE)
    assert interrupted["pending_raise"] == {"target": None, "ticks": 0}
    restarted = calculate({"eng": 2}, {"claude": 7}, 10, {"eng": 100}, interrupted, now_ms=4 * MINUTE)
    assert restarted["pending_raise"] == {"target": 9, "ticks": 1, "since": 4 * MINUTE}


def test_unused_seats_stay_unallocated_after_all_ready_demand_is_met():
    decision = calculate(
        {"plan": 1, "ci": 1, "eng": 2},
        {"claude": 8},
        10,
        {"plan": 1, "ci": 2, "eng": 1},
        {"ceilings": {"plan": 1, "ci": 1, "eng": 10}, "pending_raise": {"target": None, "ticks": 0}, "reason": ""},
        now_ms=0,
    )
    assert decision["ceilings"] == {"plan": 2, "ci": 3, "eng": 3}


def test_ceilings_stay_nonnegative_when_live_agents_already_exceed_fifty():
    decision = calculate({"plan": 10, "ci": 20, "eng": 30}, {"claude": 10}, 10, {"eng": 100}, now_ms=0)
    assert decision["ceilings"] == {"plan": 10, "ci": 20, "eng": 20}


def test_a_confirmed_raise_reason_names_the_two_seat_limit():
    previous = {
        "ceilings": {"plan": 0, "ci": 0, "eng": 2},
        "pending_raise": {"target": 10, "ticks": 2},
        "reason": "",
    }
    decision = calculate({"eng": 2}, {"claude": 8}, 20, {"eng": 100}, previous, now_ms=0)
    assert decision["reason"] == (
        "Quota seats 8 (claude 8); host room 20; ceiling 4 of 10; raise held by the two seat per tick limit."
    )


def test_ready_work_cap_replaces_the_unused_tick_limit_reason():
    previous = {
        "ceilings": {"plan": 0, "ci": 3, "eng": 10},
        "pending_raise": {"target": 34, "ticks": 3},
        "reason": "",
    }
    for _ in range(3):
        decision = calculate(
            {"eng": 9, "ci": 3, "plan": 0},
            {"claude": 22},
            22,
            {"eng": 1, "ci": 0, "plan": 0},
            previous,
            now_ms=0,
        )
        assert decision["ceilings"] == {"eng": 10, "ci": 3, "plan": 0}
        assert decision["reason"] == (
            "Quota seats 22 (claude 22); host room 22; ceiling 13 of 34; capped by ready work eng 1, ci 0, plan 0."
        )
        previous = decision


@pytest.mark.parametrize("review", [None, Review(20, ("claude",))], ids=["no review share", "review share"])
def test_ready_work_reason_counts_missing_lanes_as_zero(review: Review | None) -> None:
    decision = calculate({"eng": 9, "ci": 3}, {"claude": 22}, 22, {"eng": 1}, now_ms=0, review=review)
    assert decision["reason"] == (
        "Quota seats 22 (claude 22); host room 22; ceiling 13 of 34; capped by ready work eng 1, ci 0, plan 0."
    )


def test_reaching_the_quota_target_does_not_report_a_ready_work_cap():
    decision = calculate({"eng": 9, "ci": 3}, {"claude": 1}, 22, {"eng": 1}, now_ms=0)
    assert decision["reason"] == "Quota seats 1 (claude 1); host room 22; ceiling 13 of 13."


@pytest.mark.parametrize(
    ("reviewers", "review"),
    [({}, None), ({"review": 2}, Review(20, ("claude",)))],
    ids=["no review lane", "live reviewers"],
)
def test_idle_lanes_hold_only_their_live_agents(reviewers: dict[str, int], review: Review | None) -> None:
    decision = calculate(
        {"eng": 1, "ci": 3, "plan": 0, **reviewers},
        {"claude": 14},
        20,
        {"eng": 0, "ci": 0, "plan": 0},
        {"ceilings": {"eng": 1, "ci": 18, "plan": 0}, "pending_raise": {"target": None, "ticks": 0}},
        now_ms=0,
        review=review,
    )
    assert decision["ceilings"] == {"eng": 1, "ci": 3, "plan": 0, **reviewers}


def test_each_ready_lane_gets_a_spare_before_another_lanes_backlog():
    decision = calculate(
        {"eng": 1, "ci": 3, "plan": 0},
        {"claude": 14},
        20,
        {"eng": 4, "ci": 100, "plan": 100},
        {"ceilings": {"eng": 1, "ci": 18, "plan": 0}, "pending_raise": {"target": None, "ticks": 0}},
        now_ms=0,
    )
    assert decision["ceilings"]["eng"] >= 2
    assert decision["ceilings"]["ci"] >= 4
    assert decision["ceilings"]["plan"] >= 1
    assert sum(decision["ceilings"].values()) == 18


def test_new_ready_work_gets_a_seat_while_a_capacity_raise_is_held():
    decision = calculate(
        {"eng": 1, "ci": 3, "plan": 0},
        {"claude": 14},
        20,
        {"eng": 7, "ci": 0, "plan": 0},
        {"ceilings": {"eng": 1, "ci": 3, "plan": 0}, "pending_raise": {"target": None, "ticks": 0}},
        now_ms=0,
    )
    assert decision["ceilings"] == {"eng": 2, "ci": 3, "plan": 0}
    assert decision["pending_raise"] == {"target": 18, "ticks": 1, "since": 0}


def test_a_raise_whose_target_grows_each_tick_still_lifts_the_ceiling_on_the_third_tick():
    live = {"plan": 0, "ci": 1, "eng": 6}
    previous = {
        "ceilings": {"plan": 0, "ci": 1, "eng": 8},
        "pending_raise": {"target": None, "ticks": 0},
        "reason": "",
    }
    decisions = []
    for n, room in enumerate((15, 20, 25, 30)):
        previous = calculate(live, {"claude": 23, "codex": 10}, room, {"eng": 5}, previous, now_ms=n * MINUTE)
        decisions.append(previous)
    assert [d["pending_raise"] for d in decisions] == [
        {"target": 22, "ticks": 1, "since": 0},
        {"target": 27, "ticks": 2, "since": 0},
        {"target": 32, "ticks": 3, "since": 0},
        {"target": 37, "ticks": 3, "since": 0},
    ]
    assert [sum(d["ceilings"].values()) for d in decisions] == [9, 9, 11, 12]


def test_a_raise_at_a_three_minute_pass_lifts_on_the_second_pass():
    previous = None
    decisions = []
    for n in range(3):
        previous = calculate({"eng": 2}, {"claude": 8}, 20, {"eng": 100}, previous, now_ms=n * 3 * MINUTE)
        decisions.append(previous)
    assert [sum(d["ceilings"].values()) for d in decisions] == [3, 5, 7]
    assert decisions[1]["reason"].endswith("raise held by the two seat per tick limit.")


def test_a_pending_raise_older_code_stored_keeps_its_counted_passes():
    previous: Decision = {
        "ceilings": {"plan": 0, "ci": 0, "eng": 3},
        "pending_raise": {"target": 10, "ticks": 1},
        "reason": "",
    }
    decision = calculate({"eng": 2}, {"claude": 8}, 20, {"eng": 100}, previous, now_ms=10 * MINUTE)
    assert decision["pending_raise"] == {"target": 10, "ticks": 2, "since": 9 * MINUTE}
    assert decision["reason"].endswith("raise held at tick 2 of 3.")


@pytest.mark.feature("swarm-autoscale")
def test_a_target_that_drifts_down_and_up_keeps_counting_and_raises_on_the_third_tick() -> None:
    live = {"plan": 0, "ci": 0, "eng": 12}
    previous: Decision = {
        "ceilings": {"plan": 0, "ci": 0, "eng": 14},
        "pending_raise": {"target": None, "ticks": 0},
        "reason": "",
    }
    decisions = []
    for n, seats in enumerate((28, 26, 27, 26)):
        previous = calculate(live, {"claude": seats}, 30, {"eng": 8}, previous, now_ms=n * MINUTE)
        decisions.append(previous)
    assert [d["pending_raise"] for d in decisions] == [
        {"target": 40, "ticks": 1, "since": 0},
        {"target": 38, "ticks": 2, "since": 0},
        {"target": 39, "ticks": 3, "since": 0},
        {"target": 38, "ticks": 3, "since": 0},
    ]
    assert [d["ceilings"]["eng"] for d in decisions] == [14, 14, 16, 18]
