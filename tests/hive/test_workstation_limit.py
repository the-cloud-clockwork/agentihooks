import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import terminate_agent
from scripts.hive import admission, headroom, launch, placement, registry
from scripts.swarm import commands, controller, lease, readiness
from scripts.swarm.store import AgentRecord
from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_controller_launch import write_hive

OUTSIDE = [
    "master@aaaaaa-0001",
    "slave@aaaaaa-0001",
    "master-bbbbbb-0002",
    "engineer@bbbbbb-0001",
    "ci@bbbbbb-0002",
    "quick engineer 1",
    "quick engineer 2",
    "hand started",
]


def fill(setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, outside: int, extra: int = 0) -> None:
    slug = setup.config.slug
    workers = [setup.store.next_name(slug, "eng") for _ in range(12)]
    for number, name in enumerate(workers):
        seat = f"eng-{number + 1}@{slug}"
        record = AgentRecord(name, "eng", f"held-{number}", seat=seat, hive=readiness.ROOT)
        setup.store.put_agent(slug, replace(setup.store.start_execution(slug, record), state="working"))
    names = [*workers, *OUTSIDE[:outside], *(f"quick reader {number}" for number in range(extra))]
    open_sessions = [SimpleNamespace(name=name, target="claude", status="alive") for name in names]
    monkeypatch.setattr(commands, "hive_id", lambda: readiness.ROOT)
    monkeypatch.setattr(terminate_agent, "sessions", lambda: open_sessions)
    write_hive(setup, id=readiness.ROOT, ui="yes", max_agents=20)
    reading: dict[str, Any] = json.loads(setup.store.redis.get(headroom.key(readiness.ROOT)))
    reading["available_mb"] += admission.AGENT_MB * 40
    reading["total_mb"] += admission.AGENT_MB * 40
    reading["sessions"] = {"claude": names}
    setup.store.redis.set(headroom.key(readiness.ROOT), json.dumps(reading))
    monkeypatch.setattr(controller, "_host_reading", lambda *_: reading)
    setup.store.update(slug, local_max_agents=30)


def root_of(setup: SimpleNamespace, lane: str) -> dict[str, Any]:
    hosts, waiting = setup.launcher._placeable(setup.config, lane, {"id": "next"}, lease.now_ms(setup.store))
    assert waiting is None
    return next(hive for hive in hosts if hive["id"] == readiness.ROOT)


@pytest.mark.feature("hive-workstation-limit-counts-every-session")
def test_placement_counts_every_session_on_the_workstation_against_a_worker_start(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(setup, monkeypatch, 8)

    root = next(hive for hive in launch.loaded_hives(setup.store) if hive["id"] == readiness.ROOT)

    assert (root["agents"], root["room"]) == (20, 0)
    assert root["refusal"] == "max agents: 20 of 20 agents on the hive, fits 0 more"


@pytest.mark.feature("hive-workstation-limit-counts-every-session")
@pytest.mark.parametrize("lane", ["master", "slave"])
def test_a_full_workstation_keeps_placement_room_for_a_master_or_slave_start(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    fill(setup, monkeypatch, 8)

    assert root_of(setup, "eng")["room"] == 0
    assert root_of(setup, lane)["room"] > 0


@pytest.mark.feature("hive-workstation-limit-counts-every-session")
@pytest.mark.parametrize("outside, refused", [(8, True), (7, False)])
def test_the_local_path_counts_every_session_on_the_workstation_against_a_worker_start(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, outside: int, refused: bool
) -> None:
    fill(setup, monkeypatch, outside)
    fenced = controller.FencedRuntime(setup.store, setup.config.slug, setup.held, setup.herdr, "local")

    assert bool(fenced.placement_refusal("eng", {"id": "next"})) is refused


@pytest.mark.feature("hive-workstation-limit-counts-every-session")
def test_a_full_workstation_refuses_no_slave_start_in_the_local_path(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(setup, monkeypatch, 8)
    fenced = controller.FencedRuntime(setup.store, setup.config.slug, setup.held, setup.herdr, "local")

    assert fenced.placement_refusal("slave", {"id": "slave"}) == ""


@pytest.mark.feature("hive-workstation-limit-counts-every-session")
def test_a_placed_worker_start_reserves_no_slot_on_a_full_workstation(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(setup, monkeypatch, 8)
    selected = SimpleNamespace(hive=readiness.ROOT, master_placement=None, first=False)
    request = SimpleNamespace(name="next", lane="eng", task={"id": "next"})

    assert placement.LOCAL_FULL in setup.launcher.reserve_room(request, selected)


@pytest.mark.feature("hive-workstation-limit-counts-every-session")
def test_the_workstation_physical_cap_refuses_a_slave_start(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(setup, monkeypatch, 8, extra=10)
    write_hive(setup, max_agents=0)
    fenced = controller.FencedRuntime(setup.store, setup.config.slug, setup.held, setup.herdr, "local")
    selected = SimpleNamespace(hive=readiness.ROOT, master_placement=None, first=False)
    request = SimpleNamespace(name="slave", lane="slave", task={"id": "slave"})

    assert root_of(setup, "slave")["room"] > 0
    assert fenced.placement_refusal("slave", {"id": "slave"}) == ""
    refusal = setup.launcher.reserve_room(request, selected)
    assert f"places on hive:{readiness.ROOT}" in refusal
    assert admission.pending(setup.store.redis, readiness.ROOT) == 0
    write_hive(setup, id=readiness.ROOT, ui="yes", excluded=[], max_agents=20, master_login={"claude": "login"})
    assigned = {"id": "slave", "launch_assignment": {"harness": "claude", "account": "login"}}
    assert getattr(setup.launcher.select(setup.config, "slave", assigned), "hive", "") == readiness.ROOT


@pytest.mark.feature("hive-workstation-limit-counts-every-session")
def test_the_swarm_worker_limit_refuses_no_slave_start_on_the_workstation(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(setup, monkeypatch, 8)
    registry.update(setup.store.redis, readiness.ROOT, ["max-agents=30"])
    setup.store.update(setup.config.slug, local_max_agents=5)
    fenced = controller.FencedRuntime(setup.store, setup.config.slug, setup.held, setup.herdr, "local")
    selected = SimpleNamespace(hive=readiness.ROOT, master_placement=None, first=False)
    request = SimpleNamespace(name="slave", lane="slave", task={"id": "slave"})

    assert root_of(setup, "slave")["room"] > 0
    assert fenced.placement_refusal("slave", {"id": "slave"}) == ""
    assert setup.launcher.reserve_room(request, selected) == ""
    assert placement.LOCAL_FULL in fenced.placement_refusal("eng", {"id": "next"})
