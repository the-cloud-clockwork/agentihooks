"""Lane caps the operator sets hold as ceilings under auto scaling, and the Swarm tab reads them before the next tick."""

import json
from dataclasses import replace
from typing import Any

import pytest

from scripts import launch_admission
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


BUSY = {"eng": 9, "ci": 9, "plan": 9, "review": 9}
FIELDS = {"eng": "max_eng", "ci": "max_ci", "plan": "max_plan", "review": "max_review"}


@pytest.fixture
def auto(env: tuple[RedisStore, Any, Any], monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    store, _, _ = env
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    run(SLUG, "create", "--repo", "/repo")
    assert run(SLUG, "set", "scaling=auto") == 0
    return store


def holds(config: SwarmConfig) -> tuple[bool, bool, bool]:
    return config.caps_pinned, config.plan_cap_held, config.review_cap_held


@pytest.mark.feature("swarm-lane-cap-held-by-store")
@pytest.mark.parametrize("lane", list(FIELDS))
def test_each_cap_set_alone_bounds_its_lane(auto: RedisStore, lane: str) -> None:
    assert run(SLUG, "set", f"max-{lane}-agents=1") == 0
    for scaled in decisions(auto.config(SLUG), BUSY):
        assert getattr(scaled, FIELDS[lane]) == 1


@pytest.mark.feature("swarm-lane-cap-held-by-store")
@pytest.mark.parametrize(("lane", "other"), [("plan", "review"), ("review", "plan")])
def test_a_plan_or_review_cap_set_alone_leaves_the_other_lanes_free(auto: RedisStore, lane: str, other: str) -> None:
    assert run(SLUG, "set", f"max-{lane}-agents=1") == 0
    stored = auto.config(SLUG)
    for free in ("eng", "ci", other):
        last = decisions(stored, {**dict.fromkeys(BUSY, 0), lane: 9, free: 9})[-1]
        assert getattr(last, FIELDS[free]) > getattr(stored, FIELDS[free])


@pytest.mark.feature("swarm-lane-cap-held-by-store")
@pytest.mark.parametrize(
    ("cap", "ceilings", "held"),
    [(1, {"eng": 7, "ci": 0, "plan": 1}, True), (9, {"eng": 0, "ci": 0, "plan": 8}, False)],
    ids=["cap below the ready work", "cap over the seats"],
)
def test_autoscale_gives_the_seats_past_a_held_cap_to_the_other_lanes(
    cap: int, ceilings: dict[str, int], held: bool
) -> None:
    config = SwarmConfig(SLUG, "/repo", 2, 1, max_plan=cap, plan_cap_held=True)
    demand = autoscale.Demand({"eng": 9, "ci": 0, "plan": 9}, {"plan": 9})
    previous: dict[str, Any] = {"autoscale": {"ceilings": {"eng": 4, "ci": 0, "plan": 4}}}
    for step in range(3):
        inputs = capacity.ScaleInputs([account(cap=8)], [], demand, lambda: None, previous, now_ms=NOW + step * MINUTE)
        _, decision = capacity.autoscaled(config, inputs)
        assert decision is not None
        assert decision["ceilings"] == ceilings
        assert decision["reason"].endswith(" Set caps hold plan at 1.") is held
        previous = {"autoscale": decision}


@pytest.mark.feature("swarm-lane-cap-held-by-store")
@pytest.mark.parametrize(
    ("field", "held"),
    [
        ("max_eng", (True, False, False)),
        ("max_ci", (True, False, False)),
        ("max_plan", (False, True, False)),
        ("max_review", (False, False, True)),
        ("focus_weight", (False, False, False)),
    ],
)
def test_the_store_records_the_hold_with_the_cap(auto: RedisStore, field: str, held: tuple[bool, bool, bool]) -> None:
    returned = auto.update(SLUG, **{field: 1})
    stored = auto.config(SLUG)
    assert (getattr(stored, field), holds(stored), holds(returned)) == (1, held, held)


@pytest.mark.feature("swarm-lane-cap-held-by-store")
@pytest.mark.parametrize("command", [("start",), ("set", "max-eng-agents=9")], ids=["start", "engineers up"])
@pytest.mark.parametrize("held", [False, True], ids=["free", "held"])
def test_the_default_plan_cap_leaves_the_plan_hold_as_it_is(
    auto: RedisStore, command: tuple[str, ...], held: bool
) -> None:
    client: Any = auto.redis
    client.hset(auto.key(SLUG, "config"), mapping={"max_plan": "0", "plan_cap_held": str(held)})
    assert run(SLUG, *command) == 0
    config = auto.config(SLUG)
    assert (config.max_plan, config.plan_cap_held) == (1, held)


@pytest.mark.feature("swarm-lane-cap-held-by-store")
def test_a_plan_cap_given_at_create_is_held_on_its_lane_alone(env: tuple[RedisStore, Any, Any]) -> None:
    store, _, _ = env
    run(SLUG, "create", "--repo", "/repo", "--max-plan-agents", "2")
    assert holds(store.config(SLUG)) == (False, True, False)


@pytest.mark.feature("swarm-lane-cap-held-by-store")
def test_the_view_bounds_the_published_ceilings_by_the_new_cap(auto: RedisStore) -> None:
    ceilings = {"eng": 6, "ci": 5, "plan": 4}
    status = {
        "config": {**auto.config(SLUG).__dict__, "name": SLUG},
        "quota_capacity": {"autoscale": {"ceilings": ceilings}},
    }
    commands.publish(auto, SLUG, status, {})

    def shown() -> dict[str, Any]:
        return commands.part(auto, SLUG, "config")["config"]

    assert (shown()["lane_ceilings"], shown()["held_lanes"]) == (ceilings, [])
    assert run(SLUG, "set", "max-plan-agents=2") == 0
    assert (shown()["lane_ceilings"], shown()["held_lanes"]) == ({**ceilings, "plan": 2}, ["plan"])
    assert run(SLUG, "set", "max-plan-agents=0") == 0
    assert shown()["lane_ceilings"] == {**ceilings, "plan": 1}
    assert run(SLUG, "set", "max-eng-agents=3", "max-ci-agents=1", "max-plan-agents=2") == 0
    assert (shown()["lane_ceilings"], shown()["held_lanes"]) == (
        {"eng": 3, "ci": 1, "plan": 2},
        ["eng", "ci", "plan"],
    )
    assert run(SLUG, "set", "scaling=manual") == 0
    assert not {"lane_ceilings", "held_lanes"} & shown().keys()


@pytest.mark.feature("swarm-lane-cap-held-by-store")
def test_the_view_names_no_ceilings_before_a_tick_published_them(auto: RedisStore) -> None:
    commands.publish(auto, SLUG, {"config": auto.config(SLUG).__dict__}, {})
    assert not {"lane_ceilings", "held_lanes"} & commands.part(auto, SLUG, "config")["config"].keys()


@pytest.mark.feature("swarm-lane-cap-held-by-store")
@pytest.mark.parametrize(
    ("cap", "lane", "limit"),
    [(None, "plan", 4), (2, "plan", 2), (9, "plan", 4), (0, "plan", 1), (2, "eng", 6)],
    ids=["free", "cap below", "ceiling below", "zero keeps one planner", "other lane"],
)
def test_launch_admission_holds_the_plan_lane_at_its_cap(
    auto: RedisStore, cap: int | None, lane: str, limit: int
) -> None:
    auto.redis.set(auto.key(SLUG, "quota-capacity"), json.dumps({"configured": {"eng": 6, "ci": 5, "plan": 4}}))
    if cap is not None:
        assert run(SLUG, "set", f"max-plan-agents={cap}") == 0
    limits = launch_admission._lane_limits(auto, launch_admission.Scope("host", SLUG, lane, "next"), [])
    assert limits[0] == launch_admission.Limit(f"{lane} lane", 0, limit)


@pytest.mark.feature("swarm-lane-cap-held-by-store")
def test_smoke_a_plan_cap_set_alone_holds_after_ticks(env: tuple[RedisStore, Any, Any], auto: RedisStore) -> None:
    _, ledger, rt = env
    cli.run_tick(auto, SLUG, ledger, rt, FakeHerdr({}))
    assert run(SLUG, "set", "max-plan-agents=2") == 0
    for _ in range(3):
        cli.run_tick(auto, SLUG, ledger, rt, FakeHerdr({}))
    config = auto.config(SLUG)
    assert (config.max_plan, holds(config)) == (2, (False, True, False))
    for scaled in decisions(config, BUSY):
        assert scaled.max_plan == 2
