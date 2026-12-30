"""A swarm's max agents holds the total of its lane limits across every lane and harness, in every scaling mode."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import autoscale, capacity, cli, preempt
from scripts.swarm.store import AUTO_SCALING, MANUAL_SCALING, QUOTA_SCALING, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_ledger import api_service, ledger_server
from scripts.swarm_ledger.api import admin, schemas
from tests.store_double import StoreDouble
from tests.swarm import test_cli, test_preempt
from tests.swarm.test_capacity import _readings, account
from tests.swarm.test_tick import FakeLedger

env = test_cli.env
pytestmark = pytest.mark.unit

SLUG = "sw"
NOW = 1_800_000_000_000
ROOM = {"room": 20, "reason": "", "limit": 20, "held": False, "granted_at": NOW}
BACKLOG = autoscale.Demand({"eng": 9, "ci": 9, "plan": 0}, {})
PLAN_READY = autoscale.Demand({"eng": 5, "ci": 5, "plan": 1}, {"eng": 5, "ci": 5})
SCALINGS = [AUTO_SCALING, QUOTA_SCALING, MANUAL_SCALING]
CAPS = {"eng": 6, "ci": 4, "plan": 2, "review": 0}
NO_PLAN = {"eng": 6, "ci": 0, "plan": 0, "review": 0}


def live(**lanes: int) -> list[AgentRecord]:
    """Running agents, the given count in each lane."""
    return [AgentRecord(f"{lane}-{n}", lane, f"{lane}{n}") for lane, count in lanes.items() for n in range(count)]


def swarm(caps: tuple[int, int, int, int], max_agents: int, scaling: str = MANUAL_SCALING) -> SwarmConfig:
    eng, ci, plan, review = caps
    return SwarmConfig(
        SLUG,
        "/repo",
        max_eng=eng,
        max_ci=ci,
        max_plan=plan,
        max_review=review,
        scaling=scaling,
        max_agents=max_agents,
    )


def scaled(
    config: SwarmConfig, agents: list[AgentRecord], demand: autoscale.Demand
) -> tuple[SwarmConfig, dict[str, Any] | None, dict[str, int]]:
    """Scale the swarm once, then count the placements the quota decision makes."""
    inputs = capacity.ScaleInputs([account(cap=12, sessions=0)], agents, demand, lambda: None, {}, now_ms=NOW)
    held, decision = capacity.autoscaled(config, inputs, ROOM)
    placed = capacity.calculate(held, inputs.observations, agents, demand)
    return held, decision, {lane: len(rows) for lane, rows in placed["placements"].items()}


def lanes(config: SwarmConfig) -> dict[str, int]:
    return {"eng": config.max_eng, "ci": config.max_ci, "plan": config.max_plan, "review": config.max_review}


@pytest.fixture
def created(env: tuple[RedisStore, Any, Any], monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    store, _, _ = env
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    test_cli.run(SLUG, "create", "--repo", "/repo")
    return store


@pytest.mark.feature("swarm-max-agents-setting")
def test_a_new_swarm_and_one_stored_without_the_field_have_no_swarm_cap(created: RedisStore) -> None:
    assert created.config(SLUG).max_agents == 0
    created.redis.hdel(created.key(SLUG, "config"), "max_agents")
    assert created.config(SLUG).max_agents == 0


@pytest.mark.feature("swarm-max-agents-setting")
def test_set_stores_max_agents_and_prints_it_back(created: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    for value in (4, 50, 0):
        capsys.readouterr()
        assert test_cli.run(SLUG, "set", f"max-agents={value}") == 0
        assert json.loads(capsys.readouterr().out.splitlines()[-1])["max_agents"] == value
        assert created.config(SLUG).max_agents == value


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("value", ["x", "-1", "٣"])
def test_set_refuses_max_agents_that_is_no_whole_number(created: RedisStore, value: str) -> None:
    assert test_cli.run(SLUG, "set", "max-agents=3") == 0
    assert test_cli.run(SLUG, "set", f"max-agents={value}") == 1
    assert created.config(SLUG).max_agents == 3


@pytest.mark.feature("swarm-max-agents-setting")
def test_the_ledger_set_action_takes_max_agents_from_zero_to_fifty() -> None:
    for value in (0, 4, 50):
        body = {"action": "set", "max_agents": value}
        schemas.validate(admin.CONTROL, body)
        assert api_service.control_argv(body) == ["set", f"max-agents={value}"]
    for refused in (51, -1, "4", True):
        with pytest.raises(ValueError, match="max_agents must be a whole number from 0 to 50"):
            api_service.control_argv({"action": "set", "max_agents": refused})
    assert ledger_server.CAPS["max_agents"][1:] == ledger_server.CAPS["max_eng"][1:]


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("scaling", SCALINGS)
@pytest.mark.parametrize("max_agents", [1, 3, 5])
def test_the_total_of_every_lane_limit_is_at_most_max_agents(scaling: str, max_agents: int) -> None:
    held, _, placed = scaled(swarm((6, 4, 2, 2), max_agents, scaling), [], BACKLOG)
    assert sum(lanes(held).values()) == max_agents
    assert sum(placed.values()) == max_agents


@pytest.mark.feature("swarm-max-agents-setting")
def test_manual_scaling_splits_the_total_by_ready_work() -> None:
    held, decision, placed = scaled(swarm((6, 4, 2, 0), 5), [], BACKLOG)
    assert decision is None
    assert lanes(held) == {"eng": 2, "ci": 3, "plan": 0, "review": 0}
    assert placed == {"eng": 2, "ci": 3, "plan": 0, "review": 0}


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("numeric", [False, True], ids=["calculate", "tick worker"])
def test_the_capacity_decision_itself_reports_limits_inside_max_agents(numeric: bool) -> None:
    config, rows = swarm((6, 4, 2, 2), 5), [account(cap=12, sessions=0)]
    decision = (
        capacity.numeric_decision(capacity.numeric_inputs(config, rows, [], BACKLOG, None, None, {}))
        if numeric
        else capacity.calculate(config, rows, [], BACKLOG)
    )
    assert sum(decision["configured"].values()) == sum(decision["effective"].values()) == 5


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("scaling", SCALINGS)
@pytest.mark.parametrize("max_agents", [1, 2, 3])
def test_the_plan_floor_holds_inside_max_agents_while_urgent_work_fills_the_other_lanes(
    scaling: str, max_agents: int
) -> None:
    held, _, placed = scaled(swarm((6, 4, 0, 0), max_agents, scaling), [], PLAN_READY)
    assert held.max_plan == placed["plan"] == 1
    assert sum(lanes(held).values()) == max_agents


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("max_agents", [0, 13, 50])
def test_zero_or_a_total_above_the_lane_caps_leaves_the_manual_caps_as_they_are(max_agents: int) -> None:
    held, _, _ = scaled(swarm((6, 4, 2, 1), max_agents), live(eng=2), BACKLOG)
    assert lanes(held) == {"eng": 6, "ci": 4, "plan": 2, "review": 1}


@pytest.mark.feature("swarm-max-agents-setting")
def test_zero_leaves_automatic_scaling_unbounded() -> None:
    free, _, _ = scaled(swarm((6, 4, 0, 0), 0, AUTO_SCALING), [], BACKLOG)
    wide, _, _ = scaled(swarm((6, 4, 0, 0), 1000, AUTO_SCALING), [], BACKLOG)
    assert lanes(free) == lanes(wide)
    assert sum(lanes(free).values()) > 3


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("scaling", SCALINGS)
@pytest.mark.parametrize("max_agents", [2, 5])
def test_a_total_at_or_below_the_live_agents_spawns_nothing(scaling: str, max_agents: int) -> None:
    held, _, placed = scaled(swarm((6, 4, 0, 0), max_agents, scaling), live(eng=3, ci=2), PLAN_READY)
    assert sum(lanes(held).values()) <= max_agents
    assert sum(placed.values()) == 0


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize(("max_agents", "ci"), [(2, 0), (4, 1)])
def test_live_agents_above_a_lowered_lane_cap_count_against_the_total(max_agents: int, ci: int) -> None:
    held, _, placed = scaled(swarm((0, 4, 0, 0), max_agents), live(eng=3), BACKLOG)
    assert lanes(held) == {"eng": 0, "ci": ci, "plan": 0, "review": 0}
    assert placed == {"eng": 0, "ci": ci, "plan": 0, "review": 0}


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize(
    ("caps", "running", "demand", "total", "expected"),
    [
        (CAPS, {}, {"ci": 3}, 3, {"eng": 0, "ci": 3, "plan": 0, "review": 0}),
        (CAPS, {}, {"eng": 1}, 5, {"eng": 1, "ci": 2, "plan": 2, "review": 0}),
        (CAPS, {}, {"ci": 9}, 5, {"eng": 0, "ci": 4, "plan": 1, "review": 0}),
        (CAPS, {"plan": 1}, {"eng": 5, "plan": 1}, 2, {"eng": 1, "ci": 0, "plan": 1, "review": 0}),
        (NO_PLAN, {}, {"eng": 5, "plan": 1}, 1, {"eng": 1, "ci": 0, "plan": 0, "review": 0}),
        (CAPS, {"eng": 2}, {"plan": 1}, 2, {"eng": 2, "ci": 0, "plan": 0, "review": 0}),
        (CAPS, {"eng": 1}, {}, 0, CAPS),
        (CAPS, {"eng": 3, "ci": 2}, {}, 2, {"eng": 0, "ci": 2, "plan": 0, "review": 0}),
        (CAPS, {}, autoscale.Demand({"eng": 5, "ci": 5}, {"eng": 2}), 2, {"eng": 2, "ci": 0, "plan": 0, "review": 0}),
        (
            {**CAPS, "review": 2},
            {"review": 1},
            {"eng": 5, "review": 1},
            2,
            {"eng": 1, "ci": 0, "plan": 0, "review": 1},
        ),
    ],
    ids=[
        "ready work first",
        "spare room up to the caps",
        "a lane cap bounds its ready work",
        "a running planner is the plan seat",
        "a plan cap of zero stays zero",
        "live agents filling the total leave no plan seat",
        "zero is no total",
        "a total below the live agents",
        "urgent work before other ready work",
        "reviewers count against the total",
    ],
)
def test_the_trim_order_and_a_second_trim_changes_nothing(
    caps: dict[str, int], running: dict[str, int], demand: dict[str, int], total: int, expected: dict[str, int]
) -> None:
    once = autoscale.trimmed(caps, running, demand, total)
    assert once == expected
    assert autoscale.trimmed(once, running, demand, total) == expected


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("split", [{"eng": 2, "ci": 1, "plan": 0, "review": 0}, CAPS])
def test_the_shown_manual_caps_hold_the_plan_floor_inside_the_total(split: dict[str, int]) -> None:
    decision = {"configured": split, "effective": split, "reason": "accounts have quota"}
    held = capacity.shown(decision, swarm((6, 4, 0, 2), 5), {"plan": 1})
    assert held["configured"] == held["effective"]
    assert sum(held["configured"].values()) == 5
    assert held["configured"]["plan"] == 1


@pytest.mark.feature("swarm-max-agents-setting")
def test_the_lane_gates_read_the_stored_caps_and_leave_the_total_to_its_own_count() -> None:
    decision = {"configured": {"eng": 1, "ci": 2}, "effective": {"eng": 1, "ci": 2}, "reason": ""}
    for found in ({}, decision):
        assert capacity.caps(found, swarm((6, 4, 2, 0), 3)) == {"eng": 6, "ci": 4, "plan": 2, "review": 0}


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize(
    ("caps", "max_agents", "split", "expected"),
    [
        ((3, 3, 0, 0), 3, {"eng": 0, "ci": 3}, {"eng": 0, "ci": 3, "plan": 0, "review": 0}),
        ((2, 3, 0, 0), 5, {"eng": 5, "ci": 0}, {"eng": 2, "ci": 3, "plan": 0, "review": 0}),
    ],
    ids=["the split the last tick made by ready work", "an old split above a lowered lane cap leaves its seats"],
)
def test_the_shown_manual_caps_keep_the_last_split_inside_the_lane_caps(
    caps: tuple[int, int, int, int], max_agents: int, split: dict[str, int], expected: dict[str, int]
) -> None:
    decision = {"configured": split, "effective": split, "reason": "accounts have quota"}
    assert capacity.shown(decision, swarm(caps, max_agents), {})["effective"] == expected


@pytest.mark.feature("swarm-max-agents-setting")
def test_status_and_the_autoscale_preview_show_the_manual_caps_cut_to_the_total(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = RedisStore(StoreDouble())
    store.create(swarm((30, 20, 1, 0), 12))
    decision = {"effective": {"eng": 5, "ci": 4, "plan": 1, "review": 0}, "accounts": [], "at": 0}
    decision |= {"configured": decision["effective"], "reason": "accounts have quota"}
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps(decision))
    monkeypatch.setattr(cli, "LedgerClient", lambda: FakeLedger([]))
    monkeypatch.setattr(cli, "connect", lambda: store)
    cli.cmd_status(store, SimpleNamespace(slug=SLUG, json=False))
    out = capsys.readouterr().out
    assert "the configured caps cut to max agents 12 are in force under manual scaling; accounts have quota" in out
    assert "live of ceiling eng 0 of 5, ci 0 of 6, plan 0 of 1, review 0 of 0" in out
    fixture = tmp_path / "readings.json"
    fixture.write_text(json.dumps({**_readings(), "demand": {"eng": 20, "ci": 2, "plan": 0}}))
    cli.main([SLUG, "autoscale", "--fixture", str(fixture), "--json"])
    assert sum(json.loads(capsys.readouterr().out)["caps"].values()) == 12


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize(("max_agents", "asked"), [(1, 0), (2, 1), (0, 1)], ids=["above it", "at it", "no cap"])
def test_a_swarm_above_its_max_agents_asks_nobody_to_hand_off(
    monkeypatch: pytest.MonkeyPatch, max_agents: int, asked: int
) -> None:
    store = RedisStore(StoreDouble())
    store.create(swarm((2, 0, 0, 0), max_agents))
    monkeypatch.setattr(preempt.dispatcher, "claim_key", lambda *args: None)
    seated = {"effective": {"eng": 2, "ci": 0, "plan": 0, "review": 0}}
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps(seated))
    for row in test_preempt.HOLDERS:
        store.put_agent(SLUG, row)
    seats, config = test_preempt.lane_seats(test_preempt.ROWS["t3"]), store.config(SLUG)
    found = [preempt.run(SLUG, config, store, test_preempt.doc(), now, seats) for now in (1, 2)]
    assert [len(actions) for actions in found] == [0, asked]
    assert len(test_preempt.asks(store, "e1") + test_preempt.asks(store, "e2")) == asked
