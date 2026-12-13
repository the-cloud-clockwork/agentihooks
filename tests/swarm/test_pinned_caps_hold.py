"""Lane caps the operator sets hold as ceilings under auto scaling, and the Swarm tab reads them before the next tick."""

from dataclasses import replace
from typing import Any

import pytest

from scripts.swarm import autoscale, capacity, cli, commands, plan_cap_floor
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.swarm.test_capacity import account
from tests.swarm.test_cli import env, run
from tests.swarm.test_delivery import FakeHerdr

_fixture = env
pytestmark = pytest.mark.unit

SLUG = "sw"
NOW = 1_800_000_000_000
MINUTE = 60_000
DEMAND = {"eng": 9, "ci": 9, "plan": 0}
START = {"autoscale": {"ceilings": {"eng": 6, "ci": 6, "plan": 0}, "pending_raise": {"target": None, "ticks": 0}}}


def decisions(config: SwarmConfig, demand: dict[str, int], passes: int = 3) -> list[SwarmConfig]:
    """The scaled config of each of ``passes`` autoscale decisions a minute apart, each fed the last one's ceilings."""
    previous: dict[str, Any] = START
    found = []
    for step in range(passes):
        inputs = capacity.ScaleInputs([account(cap=12)], [], demand, lambda: None, previous, now_ms=NOW + step * MINUTE)
        scaled, decision = capacity.autoscaled(config, inputs)
        assert decision is not None
        previous = {"autoscale": decision}
        found.append(scaled)
    return found


def test_unpinned_autoscale_still_lifts_the_ceilings_past_the_stored_caps() -> None:
    config = SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1, max_plan=0, scaling="auto", caps_pinned=False)
    last = decisions(config, DEMAND)[-1]
    assert last.max_eng > 2 and last.max_ci > 1


@pytest.mark.feature("swarm-tab-caps-hold-in-auto")
def test_a_set_cap_bounds_its_lane_after_three_autoscale_decisions() -> None:
    config = SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1, max_plan=0, scaling="auto", caps_pinned=True)
    for scaled in decisions(config, DEMAND):
        assert scaled.max_eng <= 2 and scaled.max_ci <= 1


@pytest.mark.feature("swarm-tab-caps-hold-in-auto")
def test_a_pinned_zero_plan_cap_still_gets_one_seat_while_plan_work_is_ready() -> None:
    config = SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1, max_plan=0, scaling="auto", caps_pinned=True)
    last = decisions(config, {**DEMAND, "plan": 2})[-1]
    assert (last.max_plan, last.max_eng <= 2, last.max_ci <= 1) == (1, True, True)


@pytest.mark.feature("swarm-tab-caps-hold-in-auto")
def test_held_bounds_each_stored_lane_and_passes_other_lanes_through() -> None:
    config = SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1, max_plan=0, max_review=1, caps_pinned=True)
    caps = {"eng": 5, "ci": 4, "plan": 3, autoscale.REVIEW: 3, "other": 7}
    held = plan_cap_floor.held(config, caps, {"eng": 0, "ci": 0, "plan": 2})
    assert held == {"eng": 2, "ci": 1, "plan": 1, autoscale.REVIEW: 1, "other": 7}


def test_held_leaves_unpinned_ceilings_alone() -> None:
    config = SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1, max_plan=0, caps_pinned=False)
    caps = {"eng": 5, "ci": 4, "plan": 3}
    assert plan_cap_floor.held(config, caps, {"plan": 2}) == caps


@pytest.mark.feature("swarm-tab-caps-hold-in-auto")
def test_the_view_returns_the_set_cap_before_the_next_tick(env: tuple[RedisStore, Any, Any]) -> None:
    store, _, _ = env
    run(SLUG, "create", "--repo", "/repo")
    commands.publish(store, SLUG, {"config": {**store.config(SLUG).__dict__, "name": SLUG}}, {})
    assert run(SLUG, "set", "max-eng-agents=4", "max-ci-agents=3", "max-plan-agents=2") == 0
    shown = commands.part(store, SLUG, "config")["config"]
    assert (shown["max_eng"], shown["max_ci"], shown["max_plan"], shown["caps_pinned"]) == (4, 3, 2, True)


@pytest.mark.feature("swarm-tab-caps-hold-in-auto")
def test_smoke_a_cap_set_in_auto_reads_back_and_holds_after_ticks(env: tuple[RedisStore, Any, Any]) -> None:
    store, ledger, rt = env
    run(SLUG, "create", "--repo", "/repo")
    assert run(SLUG, "set", "scaling=auto") == 0
    cli.run_tick(store, SLUG, ledger, rt, FakeHerdr({}))
    assert run(SLUG, "set", "max-eng-agents=2", "max-ci-agents=1") == 0
    shown = commands.part(store, SLUG, "config")["config"]
    assert (shown["scaling"], shown["max_eng"], shown["max_ci"]) == ("auto", 2, 1)
    for _ in range(3):
        cli.run_tick(store, SLUG, ledger, rt, FakeHerdr({}))
    config = store.config(SLUG)
    assert (config.max_eng, config.max_ci, config.caps_pinned) == (2, 1, True)
    for scaled in decisions(replace(config, max_plan=0), DEMAND):
        assert scaled.max_eng <= 2 and scaled.max_ci <= 1
