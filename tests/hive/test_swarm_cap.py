from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts.hive import admission, lanes
from scripts.swarm.store import AgentRecord, SwarmConfig
from tests.hive.test_spoke import live_readiness as live_readiness
from tests.hive.test_spoke import reading
from tests.hive.test_spoke import rig as rig


@pytest.mark.feature("hive-spawn-swarm-max-agents")
@pytest.mark.parametrize("count,ceiling,allowed", [(2, 2, False), (3, 2, False), (1, 2, True), (9, 0, True)])
@pytest.mark.parametrize("ram", [True, False])
def test_swarm_ceiling_is_separate_from_the_hive_share(count: int, ceiling: int, allowed: bool, ram: bool) -> None:
    measured = reading()
    if not ram:
        measured.pop("total_mb")
    result = cast(Any, admission.room)(measured, swarm_running=count, swarm_max_agents=ceiling)
    assert (result.room > 0) is allowed
    if not allowed:
        assert result.reason == admission.MAX_AGENTS
        assert str(count) in result.detail and str(ceiling) in result.detail


@pytest.mark.feature("hive-spawn-swarm-max-agents")
def test_a_capped_spoke_keeps_its_offer_queued_until_the_live_cap_changes(rig: Any) -> None:
    live = SimpleNamespace(count=2, cap=2)
    checked: list[str] = []

    def swarm_room(exclude: str) -> tuple[int, int]:
        checked.append(exclude)
        return live.count, live.cap

    rig.spoke.config = replace(rig.config, swarm_room=swarm_room)
    assert rig.spoke.poll() == "held"
    rig.runtime.spawn.assert_not_called()
    rig.tasks.request.assert_not_called()
    assert checked == [""]
    live.cap = 3
    assert rig.spoke.poll() == "started"
    rig.runtime.spawn.assert_called_once()
    assert checked == ["", "", rig.request.name]
    assert rig.queue.take(0) is None


@pytest.mark.feature("hive-spawn-swarm-max-agents")
@pytest.mark.parametrize("ceiling", [0, 2])
def test_a_spoke_below_its_cap_launches_the_last_admitted_slot(rig: Any, ceiling: int) -> None:
    agents = {"other"}

    def swarm_room(exclude: str) -> tuple[int, int]:
        return len(agents - {exclude}), ceiling

    def request(_event: Any) -> Any:
        agents.add(rig.request.name)
        return rig.request

    rig.tasks.request.side_effect = request
    rig.spoke.config = replace(rig.config, swarm_room=swarm_room)
    assert rig.spoke.poll() == "started"
    rig.runtime.spawn.assert_called_once()


@pytest.mark.feature("hive-spawn-swarm-max-agents")
def test_a_positive_ceiling_below_cap_preserves_the_spokes_resource_room(rig: Any) -> None:
    before = rig.spoke._room(take=True)
    rig.spoke.config = replace(rig.config, swarm_room=lambda _exclude: (200, 201))
    assert rig.spoke._room(take=True) == before


@pytest.mark.feature("hive-spawn-swarm-max-agents")
def test_a_worker_arriving_after_take_refuses_the_launch(rig: Any) -> None:
    agents = {"other"}

    def swarm_room(exclude: str) -> tuple[int, int]:
        return len(agents - {exclude}), 2

    def request(_event: Any) -> Any:
        agents.update((rig.request.name, "racing-worker"))
        return rig.request

    rig.tasks.request.side_effect = request
    rig.spoke.config = replace(rig.config, swarm_room=swarm_room)
    assert rig.spoke.poll() == "retry"
    rig.tasks.request.assert_called_once()
    rig.runtime.spawn.assert_not_called()
    rig.clock.now += 20
    assert rig.queue.take(0) is not None


@pytest.mark.feature("hive-spawn-swarm-max-agents")
def test_kept_lane_spokes_read_live_counts_and_settings_across_hives() -> None:
    configs = {slug: SwarmConfig(slug, "/repo", 1, 1, engine="events", max_agents=3) for slug in ("a", "b")}
    agents = [
        AgentRecord("master", "master", "", hive="hive-a"),
        AgentRecord("slave", "slave", "", hive="hive-a"),
        AgentRecord("one", "eng", "", hive="hive-a", harness="claude"),
        AgentRecord("two", "ci", "", hive="hive-b", harness="codex", state="starting"),
        AgentRecord("ended", "plan", "", state="ended"),
        AgentRecord("finished", "review", "", state="finished"),
    ]
    store = SimpleNamespace(slugs=lambda: list(configs), config=configs.__getitem__, agents=Mock(return_value=agents))
    bus = Mock()
    bus.for_swarm.return_value = bus
    held: dict[Any, Any] = {}
    first = lanes.spokes(store, bus, Mock(), "hive-a", ("eng",), held)
    assert cast(Any, first[0].config).swarm_room("") == (2, 3)
    assert cast(Any, first[0].config).swarm_room("two") == (1, 3)
    store.agents.assert_called_with("a")
    configs["a"] = replace(configs["a"], max_agents=1)
    agents.append(AgentRecord("three", "plan", "", hive="hive-c"))
    second = lanes.spokes(store, bus, Mock(), "hive-a", ("eng",), held)
    assert second[0] is first[0]
    assert cast(Any, second[0].config).swarm_room("") == (3, 1)
    assert cast(Any, second[1].config).swarm_room("") == (3, 3)
    store.agents.assert_called_with("b")
