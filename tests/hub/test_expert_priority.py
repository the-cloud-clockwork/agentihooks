from types import SimpleNamespace

import pytest

from scripts.hive import headroom, registry
from scripts.swarm import expert_lineage, expert_seat
from tests.hub.test_admission import SLUG, _lineage_running, ask
from tests.hub.test_admission import rig as rig
from tests.hub.test_expert_room import _measured
from tests.swarm.test_expert_seat import Placing


@pytest.mark.feature("hub-admission-expert-room-reserve")
@pytest.mark.parametrize("lane", ["eng", "ci", "plan"])
@pytest.mark.parametrize("cap", ["48", "auto"])
@pytest.mark.parametrize("room", [1, 13, 26])
def test_workers_leave_rising_room_for_the_expert_until_the_expert_seat_pass(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, lane: str, cap: str, room: int
) -> None:
    lineage = _lineage_running(rig, monkeypatch, SLUG, "")
    rig.rows["t1"]["lane"] = lane
    if lane == "plan":
        rig.rows["t1"]["kind"] = "plan"
    _measured(rig, cap, room)
    answer = rig.admitter.admit(SLUG, ask(lane=lane))
    assert answer is not None
    if room == 1:
        assert "kept for expert lineages waiting for an expert" in answer.get("held", "")
        assert rig.store.claimant(SLUG, "t1") is None
        assert rig.ledger.writes == []
    else:
        assert "held" not in answer
        assert rig.store.claimant(SLUG, "t1") == answer["name"]
    runtime = Placing()
    actions = expert_seat.run(SLUG, rig.store.config(SLUG), rig.store, runtime, 8_000)
    assert any("spawned expert" in line for line in actions), actions
    [expert] = [agent for agent in rig.store.agents(SLUG) if agent.lane == "expert"]
    assert expert.task == lineage
    assert rig.store.seats.occupant(expert.seat).occupant == expert.name
    admitted = rig.admitter.admit(SLUG, ask(lane=lane))
    assert admitted is not None and "held" not in admitted
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]


@pytest.mark.feature("hub-admission-expert-room-reserve")
@pytest.mark.parametrize("cap", ["48", "auto"])
def test_waiting_expert_priority_outlives_readings_and_old_hold_periods_until_the_lineage_ends(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, cap: str
) -> None:
    lineage = _lineage_running(rig, monkeypatch, SLUG, "")
    _measured(rig, cap, 26)
    rig.store.redis.delete(headroom.key("hive-a"))
    for elapsed in (0, expert_lineage.HOLD_MS, expert_lineage.HOLD_MS + expert_lineage.OPEN_MS):
        rig.admitter.clock = lambda elapsed=elapsed: 7_000 + elapsed
        registry.beat(rig.store.redis, "hive-a", {"heartbeat_at": rig.admitter.clock()})
        assert rig.admitter._full("hive-a", 0) == ""
        assert any(row.id == lineage for row in expert_lineage.waiting(rig.store, SLUG, rig.store.agents(SLUG)))
        assert rig.store.claimant(SLUG, "t1") is None
    expert_lineage.stop(rig.store, SLUG, lineage, "master@a1b2c3-0001", "mission ended", 9_000)
    admitted = rig.admitter.admit(SLUG, ask())
    assert admitted is not None and "held" not in admitted
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]
