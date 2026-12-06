"""A swarm's max agents caps the total of its lane caps across every lane and harness, in auto and manual scaling."""

import json
from typing import Any

import pytest

from scripts.swarm import autoscale, capacity
from scripts.swarm.store import AUTO_SCALING, MANUAL_SCALING, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_ledger import api_service
from tests.swarm import test_cli
from tests.swarm.test_capacity import account

env = test_cli.env
pytestmark = pytest.mark.unit

SLUG = "sw"
NOW = 1_800_000_000_000
ROOM = {"room": 20, "reason": "", "limit": 20, "held": False, "granted_at": NOW}
BACKLOG = {"eng": 9, "ci": 9, "plan": 0}
PLAN_READY = {"eng": 5, "ci": 0, "plan": 1}
SCALINGS = [AUTO_SCALING, MANUAL_SCALING]
CAPS = {"eng": 6, "ci": 4, "plan": 2, "review": 0}
NO_PLAN = {"eng": 6, "ci": 0, "plan": 0, "review": 0}


def live(**lanes: int) -> list[AgentRecord]:
    """Running agents, the given count in each lane."""
    return [AgentRecord(f"{lane}-{n}", lane, f"{lane}{n}") for lane, count in lanes.items() for n in range(count)]


def scaled(
    agents: list[AgentRecord],
    demand: dict[str, int],
    scaling: str,
    caps: tuple[int, int, int],
    max_agents: int,
) -> tuple[SwarmConfig, dict[str, Any] | None, dict[str, int]]:
    """Scale a swarm with the stored eng, ci and plan caps and its max agents, then count the placements made."""
    eng, ci, plan = caps
    config = SwarmConfig(SLUG, "/repo", max_eng=eng, max_ci=ci, max_plan=plan, scaling=scaling, max_agents=max_agents)
    inputs = capacity.ScaleInputs([account(cap=12, sessions=len(agents))], agents, demand, lambda: None, {}, now_ms=NOW)
    config, decision = capacity.autoscaled(config, inputs, ROOM)
    placed = capacity.calculate(config, inputs.observations, agents, demand)
    return config, decision, {lane: len(rows) for lane, rows in placed["placements"].items()}


def lanes(config: SwarmConfig) -> tuple[int, int, int, int]:
    """The eng, ci, plan and review caps of a config."""
    return config.max_eng, config.max_ci, config.max_plan, config.max_review


@pytest.fixture
def created(env: tuple[RedisStore, Any, Any], monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    store, _, _ = env
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    test_cli.run(SLUG, "create", "--repo", "/repo")
    store.redis.hdel(store.key(SLUG, "config"), "max_agents")
    return store


@pytest.mark.feature("swarm-max-agents-setting")
def test_set_stores_and_echoes_max_agents_on_a_swarm_stored_without_it(
    created: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert created.config(SLUG).max_agents == 0
    capsys.readouterr()
    assert test_cli.run(SLUG, "set", "max-agents=4") == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["max_agents"] == 4
    assert created.config(SLUG).max_agents == 4
    assert test_cli.run(SLUG, "set", "max-agents=50") == 0
    assert created.config(SLUG).max_agents == 50
    assert test_cli.run(SLUG, "set", "max-agents=0") == 0
    assert created.config(SLUG).max_agents == 0


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("value", ["51", "x", "-1"])
def test_set_refuses_max_agents_outside_zero_to_fifty(
    created: RedisStore, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    assert test_cli.run(SLUG, "set", "max-agents=3") == 0
    before = created.config(SLUG)
    capsys.readouterr()
    assert test_cli.run(SLUG, "set", f"max-agents={value}") == 1
    assert capsys.readouterr().err.startswith("swarm: ")
    assert created.config(SLUG) == before


@pytest.mark.feature("swarm-max-agents-setting")
def test_auto_scaling_caps_the_lane_ceilings_at_max_agents() -> None:
    _, open_decision, _ = scaled([], BACKLOG, AUTO_SCALING, (6, 4, 0), 0)
    assert open_decision is not None
    assert sum(open_decision["ceilings"].values()) > 3
    assert "swarm max agents" not in open_decision["reason"]
    config, decision, placed = scaled([], BACKLOG, AUTO_SCALING, (6, 4, 0), 3)
    assert lanes(config) == (2, 1, 0, 0)
    assert decision is not None
    assert decision["ceilings"] == {"plan": 0, "ci": 1, "eng": 2}
    assert open_decision["reason"].endswith(".")
    assert decision["reason"] == f"{open_decision['reason'][:-1]}; swarm max agents 3."
    assert (placed["eng"], placed["ci"], placed["plan"]) == (2, 1, 0)


@pytest.mark.feature("swarm-max-agents-setting")
def test_manual_scaling_trims_the_stored_caps_to_max_agents_by_demand() -> None:
    config, decision, placed = scaled([], BACKLOG, MANUAL_SCALING, (6, 4, 0), 5)
    assert lanes(config) == (3, 2, 0, 0)
    assert decision is None
    assert (placed["eng"], placed["ci"], placed["plan"]) == (3, 2, 0)


@pytest.mark.feature("swarm-max-agents-setting")
def test_the_store_reads_max_agents_back_and_zero_for_a_swarm_stored_without_it() -> None:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig(SLUG, "/repo", 2, 2, max_agents=7))
    assert store.config(SLUG).max_agents == 7
    store.redis.hdel(store.key(SLUG, "config"), "max_agents")
    assert store.config(SLUG).max_agents == 0


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("value", [0, 50])
def test_a_config_takes_max_agents_from_zero_to_fifty(value: int) -> None:
    assert SwarmConfig(SLUG, "/repo", 2, 2, max_agents=value).max_agents == value


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("value", [-1, 51, True, "3", 2.0])
def test_a_config_refuses_max_agents_outside_whole_numbers_from_zero_to_fifty(value: object) -> None:
    with pytest.raises(SwarmError) as refused:
        SwarmConfig(SLUG, "/repo", 2, 2, max_agents=value)  # type: ignore[arg-type]
    assert str(refused.value) == "max agents must be a whole number from 0 to 50, 0 for no cap"


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("scaling", SCALINGS)
def test_max_agents_trims_the_plan_and_review_caps_with_the_rest(scaling: str) -> None:
    config = SwarmConfig(SLUG, "/repo", max_eng=6, max_ci=4, max_plan=2, max_review=2, scaling=scaling, max_agents=1)
    inputs = capacity.ScaleInputs([account(cap=12, sessions=0)], [], BACKLOG, lambda: None, {}, now_ms=NOW)
    config, _ = capacity.autoscaled(config, inputs, ROOM)
    assert sum(lanes(config)) == 1
    assert (config.max_plan, config.max_review) == (0, 0)


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("scaling", SCALINGS)
def test_the_plan_seat_holds_inside_a_cap_of_one(scaling: str) -> None:
    config, _, placed = scaled([], PLAN_READY, scaling, (6, 0, 0), 1)
    assert lanes(config) == (0, 0, 1, 0)
    assert (placed["eng"], placed["ci"], placed["plan"]) == (0, 0, 1)


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("scaling", SCALINGS)
def test_a_cap_below_the_live_agents_keeps_every_live_seat_and_spawns_nothing(scaling: str) -> None:
    config, _, placed = scaled(live(eng=3, ci=2), BACKLOG, scaling, (6, 4, 0), 2)
    assert lanes(config) == (3, 2, 0, 0)
    assert sum(placed.values()) == 0


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize(("max_agents", "ci"), [(2, 0), (4, 1)])
def test_live_agents_above_a_lowered_lane_cap_count_against_max_agents(max_agents: int, ci: int) -> None:
    config, _, placed = scaled(live(eng=3), BACKLOG, MANUAL_SCALING, (0, 4, 0), max_agents)
    assert lanes(config) == (0, ci, 0, 0)
    assert (placed["eng"], placed["ci"], placed["plan"]) == (0, ci, 0)


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize("max_agents", [0, 10])
def test_zero_or_a_cap_at_the_total_leaves_the_manual_caps_as_they_are(max_agents: int) -> None:
    config, _, _ = scaled([], BACKLOG, MANUAL_SCALING, (6, 4, 0), max_agents)
    assert lanes(config) == (6, 4, 0, 0)


@pytest.mark.feature("swarm-max-agents-setting")
@pytest.mark.parametrize(
    ("caps", "running", "demand", "total", "trimmed"),
    [
        (CAPS, {}, {"ci": 3}, 3, {"eng": 0, "ci": 3, "plan": 0, "review": 0}),
        (CAPS, {}, {"eng": 1}, 5, {"eng": 2, "ci": 2, "plan": 1, "review": 0}),
        (CAPS, {}, {"ci": 9}, 5, {"eng": 1, "ci": 4, "plan": 0, "review": 0}),
        (CAPS, {"plan": 1}, {"eng": 5, "plan": 1}, 2, {"eng": 1, "ci": 0, "plan": 1, "review": 0}),
        (NO_PLAN, {}, {"eng": 5, "plan": 1}, 1, {"eng": 1, "ci": 0, "plan": 0, "review": 0}),
        (CAPS, {"eng": 2}, {"plan": 1}, 2, {"eng": 2, "ci": 0, "plan": 0, "review": 0}),
        (CAPS, {}, {"eng": 5}, 1, {"eng": 1, "ci": 0, "plan": 0, "review": 0}),
        (CAPS, {"eng": 1}, {}, 0, CAPS),
        ({**NO_PLAN, "eng": 0, "ci": 4}, {"eng": 3}, {"ci": 9}, 4, {"eng": 0, "ci": 1, "plan": 0, "review": 0}),
        (CAPS, {"eng": 2}, {"eng": 1, "ci": 1}, 4, {"eng": 3, "ci": 1, "plan": 0, "review": 0}),
    ],
    ids=[
        "ready work first",
        "spare room up to the caps",
        "a lane cap bounds its ready work",
        "the plan seat comes first only while plan runs none",
        "a plan cap of zero stays zero",
        "live agents filling the cap hold the plan seat",
        "no plan seat without plan work",
        "zero is no cap",
        "live agents above a lowered lane cap still count",
        "a lane's ready work sits on top of its live agents",
    ],
)
def test_the_trim_keeps_live_seats_then_the_plan_seat_then_splits_the_room(
    caps: dict[str, int], running: dict[str, int], demand: dict[str, int], total: int, trimmed: dict[str, int]
) -> None:
    assert autoscale.trimmed(caps, running, demand, total) == trimmed


@pytest.mark.feature("swarm-max-agents-setting")
def test_the_ledger_set_action_sends_max_agents_within_zero_to_fifty() -> None:
    assert api_service.control_argv({"action": "set", "max_agents": 4}) == ["set", "max-agents=4"]
    assert api_service.control_argv({"action": "set", "max_agents": 0}) == ["set", "max-agents=0"]
    for refused in (51, -1, "4"):
        with pytest.raises(ValueError, match="max_agents must be a whole number from 0 to 50"):
            api_service.control_argv({"action": "set", "max_agents": refused})
