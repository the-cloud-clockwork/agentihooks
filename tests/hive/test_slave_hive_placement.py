"""A master's slave seat is placed on a hive beside its master under the distributed controller."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import seat_crons, tick
from scripts.swarm.controller import FencedRuntime, _hive_lane
from scripts.swarm.profile_choice import ProfileDecision
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import slave_seats
from scripts.swarm_v2.runtime.base import RuntimeRouter
from scripts.swarm_v2.runtime.routed import RoutedRuntime
from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_controller_launch import write_hive

pytestmark = pytest.mark.unit

SLUG = "fixture"
MASTER_SEAT = f"master@{SLUG}"
SLAVE_SEAT = f"slave@{SLUG}"


def _distributed(setup: Any) -> FencedRuntime:
    setup.herdr._profile_decision.return_value = ProfileDecision("master", "lane", "master")
    routed = RoutedRuntime(setup.herdr, RuntimeRouter([]))
    return FencedRuntime(setup.store, setup.config.slug, setup.held, routed, "distributed")


def _master(hive: str) -> AgentRecord:
    return AgentRecord(
        "fixture-master-1",
        "master",
        "master",
        seat=MASTER_SEAT,
        harness="claude",
        model="opus",
        effort="high",
        account="account",
        state="working",
        hive=hive,
    )


def _led(setup: Any, hive: str, **fields: Any) -> None:
    """A live master on ``hive``, which stores the login the master runs on."""
    setup.store.put_agent(SLUG, _master(hive))
    write_hive(setup, id=hive, **{"ui": "yes", "excluded": [], "master_login": {"claude": "account"}, **fields})


@pytest.mark.feature("slave-seat-hive-placement")
def test_the_hive_controller_routes_a_slave_pinned_to_its_masters_hive(setup: Any) -> None:
    fenced = _distributed(setup)
    pinned = {"id": "slave", "seat": SLAVE_SEAT, "hive": "root"}
    placement = fenced.runtime.router.placement
    assert placement is not None
    assert placement.backend_for("slave", pinned) == "hive"


@pytest.mark.feature("slave-seat-hive-placement")
def test_the_hive_lane_check_accepts_the_slave_like_the_master() -> None:
    assert _hive_lane("master", {}, False) is True
    assert _hive_lane("slave", {}, False) is True
    assert _hive_lane("slave", {}, True) is True


@pytest.mark.feature("slave-seat-hive-placement")
def test_the_distributed_controller_places_the_slave_on_a_hive_that_hosts_its_master(setup: Any) -> None:
    _led(setup, "home")
    fenced = _distributed(setup)
    task = {"id": "slave", "seat": SLAVE_SEAT, "hive": "home"}
    assert fenced.placement_refusal("slave", {"id": "slave", "seat": SLAVE_SEAT}) == ""
    assert fenced.placement_refusal("slave", task) == ""
    assert fenced.runtime.hive_launch.select(setup.config, "slave", task).hive == "home"
    setup.herdr.spawn.assert_not_called()


@pytest.mark.feature("slave-seat-hive-placement")
def test_a_slave_pinned_to_its_masters_hive_is_selected_there(setup: Any) -> None:
    _led(setup, "first")
    _led(setup, "second")
    fenced = _distributed(setup)
    pinned = {"id": "slave", "seat": SLAVE_SEAT, "hive": "second"}
    assert fenced.runtime.hive_launch.select(setup.config, "slave", pinned).hive == "second"


@pytest.mark.feature("slave-seat-hive-placement")
def test_the_distributed_controller_spawns_the_pinned_slave_through_the_hive_runtime(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for hive in ("first", "second"):
        _led(setup, hive)
    fenced = _distributed(setup)
    pinned = {"id": "slave", "seat": SLAVE_SEAT, "hive": "second"}
    assert fenced.placement_refusal("slave", pinned) == ""
    hive_spawn, original = Mock(return_value="placed on the hive"), Mock()
    monkeypatch.setattr(fenced.runtime, "spawn", hive_spawn)
    monkeypatch.setattr(fenced.runtime, "original_runtime", original)
    assert fenced.spawn(setup.config, "slave", "name", pinned) == "placed on the hive"
    hive_spawn.assert_called_once_with(setup.config, "slave", "name", {**pinned, "controller_epoch": setup.held.epoch})
    original.spawn.assert_not_called()
    setup.herdr.spawn.assert_not_called()


@pytest.mark.feature("slave-seat-hive-placement")
def test_a_slave_pinned_to_a_gone_hive_waits_for_its_masters_hive(setup: Any) -> None:
    write_hive(setup, id="home", ui="yes", excluded=[])
    fenced = _distributed(setup)
    refused = fenced.placement_refusal("slave", {"id": "slave", "seat": SLAVE_SEAT, "hive": "gone"})
    assert refused
    assert not refused.startswith("the workstation hive spawns")


@pytest.mark.feature("slave-seat-hive-placement")
def test_the_master_hive_list_admits_the_slave_on_its_masters_listed_hive(setup: Any) -> None:
    _led(setup, "home", ui="no", excluded=["master"])
    config = setup.store.update(setup.config.slug, master_hives=["home"])
    fenced = _distributed(setup)
    assert fenced.runtime.hive_launch.select(config, "master", {"id": "master"}).hive == "home"
    selected = fenced.runtime.hive_launch.select(config, "slave", {"id": "slave", "seat": SLAVE_SEAT, "hive": "home"})
    assert selected.hive == "home"


@pytest.mark.feature("slave-seat-hive-placement")
def test_the_distributed_controller_still_places_an_engineer_on_a_headless_hive(setup: Any) -> None:
    fenced = _distributed(setup)
    setup.herdr._profile_decision.return_value = ProfileDecision("engineer", "task", "engineer")
    assert fenced.placement_refusal("eng", {"id": "task"}) == ""
    assert fenced.runtime.hive_launch.select(setup.config, "eng", {"id": "task"}).hive == "remote"


@pytest.fixture
def swarm() -> RedisStore:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    return store


def _run_tasks(swarm: RedisStore, master: AgentRecord) -> list[tuple[str, dict[str, str]]]:
    master = replace(master, name=swarm.next_name(SLUG, "master"))
    swarm.start_execution(SLUG, master)
    swarm.seats.occupy(MASTER_SEAT, master.name, at=1)
    calls: list[tuple[str, dict[str, str]]] = []

    def refusal(lane: str, task: dict[str, str]) -> str:
        calls.append((lane, task))
        return "held for the test"

    runtime = SimpleNamespace(live_names=lambda: {master.name}, placement_refusal=refusal)
    slave_seats.run(SLUG, swarm.config(SLUG), swarm, runtime, {}, 777)
    return calls


@pytest.mark.feature("slave-seat-hive-placement")
def test_run_pins_the_slave_placement_to_its_masters_hive(swarm: RedisStore) -> None:
    calls = _run_tasks(swarm, _master("hive-a"))
    assert calls == [("slave", {"id": "slave", "seat": SLAVE_SEAT, "hive": "hive-a"})]


@pytest.mark.feature("slave-seat-hive-placement")
def test_run_leaves_the_slave_unpinned_when_its_master_names_no_hive(swarm: RedisStore) -> None:
    calls = _run_tasks(swarm, _master(""))
    assert calls == [("slave", {"id": "slave", "seat": SLAVE_SEAT})]


def _placed_task(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, master: AgentRecord) -> dict[str, Any]:
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)
    tasks: list[dict[str, Any]] = []

    def spawn(config: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> tick.Placed:
        tasks.append(task)
        return tick.Placed("local:pane", "claude", account="account", model="opus", effort="high")

    runtime = SimpleNamespace(spawn=spawn, retire=lambda agent: None)
    slave_seats._place(SLUG, swarm.config(SLUG), swarm, runtime, "slave", master, 777)
    return tasks[0]


@pytest.mark.feature("slave-seat-hive-placement")
def test_place_spawns_the_slave_pinned_to_its_masters_hive(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _placed_task(swarm, monkeypatch, _master("hive-a"))["hive"] == "hive-a"


@pytest.mark.feature("slave-seat-hive-placement")
def test_place_spawns_the_slave_unpinned_when_its_master_names_no_hive(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "hive" not in _placed_task(swarm, monkeypatch, _master(""))
