"""A hive with no agent slot left takes no offer: it leaves the offer on the lane queue for a hive that has one."""

import re
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import lanes, registry, spoke
from scripts.hub import slots
from scripts.swarm import expert_lineage, readiness
from scripts.swarm.probe import ROOT
from scripts.swarm.store import AgentRecord, SwarmConfig
from tests.hub.test_expert_room import _measured
from tests.swarm.test_events_placement import _capped, _launching
from tests.swarm.test_events_placement import rig as rig
from tests.swarm.test_expert_mission import GOOD
from tests.swarm.test_readiness import NOW, SLUG, doc, snapshot, task

pytestmark = pytest.mark.unit

PLAIN = [task("plain")]


class Hives:
    """Lane spokes of several hives on one bus, each taking from the same queues and asking the same hub."""

    def __init__(self, rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caps: dict[str, int]) -> None:
        from scripts import serena_router_daemon

        self.rig, self.now, self.max_agents, self.wall = rig, 0, 0, 7_000
        monkeypatch.setattr(registry, "wall_ms", lambda: self.wall)
        rig.admitter.clock = lambda: self.wall
        self.reading: dict[str, Any] = {"cpus": 32, "load5": 0}
        _capped(rig, monkeypatch, caps)
        for hive in caps:
            registry.beat(rig.redis, hive, {"repos": ["/repo"]})
        monkeypatch.setattr(spoke.Spoke, "_measure", lambda _: self.reading)
        monkeypatch.setattr(serena_router_daemon, "ensure", lambda: True)
        self.bus = open_bus(BusConfig(scoped=True), clock=lambda: self.now)
        slots.serve(cast(Bus, self.bus), admitter=rig.admitter)
        self.store = SimpleNamespace(
            slugs=lambda: [SLUG],
            config=lambda slug: SwarmConfig(slug, "/repo", 9, 9, engine="events", max_agents=self.max_agents),
            agents=Mock(side_effect=rig.store.agents),
            redis=rig.redis,
            key=rig.store.key,
        )
        self.held: dict[str, dict[Any, Any]] = {}
        self.runtime = _launching()

    def offer(self, tasks: list[dict[str, Any]]) -> None:
        readiness.publish(self.bus.for_swarm(SLUG), snapshot(doc(tasks)), NOW)

    def run(self, hive: str, taken: tuple[str, ...] = ("eng",)) -> list[str]:
        held = self.held.setdefault(hive, {})
        return lanes.run_once(self.store, self.bus, self.runtime, hive, taken, 0, held)

    def works(self, hive: str, lane: str = "ci", state: str = "working") -> None:
        name = self.rig.store.next_name(SLUG, lane)
        record = AgentRecord(name, lane, "", seat=f"{name}@{SLUG}", started_at=1, hive=hive)
        self.rig.store.put_agent(SLUG, replace(self.rig.store.start_execution(SLUG, record), state=state))

    def started(self) -> list[str]:
        return [call.args[0].task["id"] for call in self.runtime.spawn.call_args_list]


@pytest.fixture
def hives(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    opened: list[Hives] = []

    def build(**caps: int) -> Hives:
        opened.append(Hives(rig, monkeypatch, {name.replace("_", "-"): cap for name, cap in caps.items()}))
        return opened[-1]

    yield build
    for each in opened:
        each.bus.close()


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
@pytest.mark.parametrize("cap", [0, 2])
def test_a_hive_at_its_limit_leaves_the_offer_and_the_hive_with_a_slot_starts_it_at_once(
    hives: Any, capsys: pytest.CaptureFixture[str], cap: int
) -> None:
    found = hives(hive_a=cap, hive_b=1)
    for _ in range(cap):
        found.works("hive-a")
    found.works("hive-a", "master")
    found.works("hive-b", state="finished")
    found.offer(PLAIN)

    assert found.run("hive-a") == ["held"]
    assert found.run("hive-b") == ["started"]
    assert found.started() == ["plain"]
    assert "refused" not in capsys.readouterr().err


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_a_hive_one_below_its_limit_takes_the_offer(hives: Any) -> None:
    found = hives(hive_a=2)
    found.works("hive-a")
    found.works("hive-b")
    found.offer(PLAIN)

    assert found.run("hive-a") == ["started"]
    assert found.run("hive-a") == ["held"]


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_a_hive_with_no_limit_takes_the_offer_and_lists_its_agents_once_for_the_lane(hives: Any) -> None:
    found = hives()
    registry.beat(found.rig.redis, "hive-a", {"heartbeat_at": 6_000})
    found.works("hive-a")
    found.offer(PLAIN)

    assert found.run("hive-a") == ["started"]
    found.store.agents.assert_called_once_with(SLUG)


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_a_launch_that_fills_the_hive_stops_the_next_lane_of_the_same_pass(hives: Any) -> None:
    found = hives(hive_a=1)
    found.offer([task("plain"), task("check", lane="ci")])

    assert found.run("hive-a", ("eng", "ci")) == ["started", "held"]
    left = found.bus.for_swarm(SLUG).queue(
        readiness.queue_name(SLUG, "ci"), found.held["hive-a"][SLUG, "ci"].config.policy
    )
    assert left.take(0).event.key == "check"


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_the_lanes_of_a_pass_share_one_agent_list_per_swarm(hives: Any) -> None:
    found = hives(hive_a=5)
    found.max_agents = 50

    assert found.run("hive-a", ("eng", "ci", "plan")) == ["empty"] * 3
    found.store.agents.assert_called_once_with(SLUG)
    found.run("hive-a", ("eng", "ci", "plan"))
    assert found.store.agents.call_count == 2


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_root_takes_only_the_task_no_other_hive_may_run_once_its_last_slots_are_kept(
    hives: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    found = hives(root=2, hive_b=1)
    found.works("")
    found.rig.admitter.count_waiting()
    found.offer([task("plain"), task("desk", workstation=True)])

    assert found.run(ROOT) == ["started"]
    assert found.started() == ["desk"]
    found.now += readiness.UNFIT_NAK_MS
    assert found.run("hive-b") == ["started"]
    assert found.started() == ["desk", "plain"]
    assert "refused" not in capsys.readouterr().err


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_root_counts_its_open_sessions_outside_the_swarms(hives: Any) -> None:
    found = hives(root=1)
    found.reading = {**found.reading, "sessions": {"claude": ["the operator's own"]}}
    found.offer([task("desk", workstation=True)])

    assert found.run(ROOT) == ["held"]
    found.reading = {**found.reading, "sessions": {}}
    assert found.run(ROOT) == ["started"]


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_the_hub_records_the_root_slots_it_keeps_only_when_their_number_changes(
    hives: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = hives(root=2)

    def kept() -> int:
        record: dict[str, Any] = registry.show(found.rig.redis, ROOT) or {}
        return registry.slots_kept(record, found.wall)

    found.rig.admitter.count_waiting()
    assert kept() == 1

    written = Mock(side_effect=AssertionError("an unchanged count was written"))
    with monkeypatch.context() as patched:
        patched.setattr("scripts.events.redis_state.RedisStateStore.update", written)
        found.rig.admitter.count_waiting()
    registry.beat(found.rig.redis, ROOT, {"heartbeat_at": 7_000})
    assert kept() == 1
    monkeypatch.setattr(found.rig.admitter.view, "waiting", lambda *_: 0)
    found.rig.admitter.count_waiting()
    assert kept() == 0


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_root_takes_any_task_again_once_the_hub_stopped_counting_the_slots_it_keeps(
    hives: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    found = hives(root=1)
    found.rig.admitter.count_waiting()
    found.wall += registry.KEPT_SLOTS_MS // 2
    found.rig.admitter.count_waiting()
    monkeypatch.setattr(found.rig.admitter.view, "waiting", Mock(side_effect=SystemExit("no ledger")))
    found.wall += registry.KEPT_SLOTS_MS - 1
    found.rig.admitter.count_waiting()
    found.offer(PLAIN)
    assert found.run(ROOT) == ["empty"]
    assert "not counted: SystemExit" in capsys.readouterr().err

    monkeypatch.setattr(found.rig.admitter.view, "waiting", lambda *_: 0)
    found.wall += 1
    found.now += readiness.UNFIT_NAK_MS
    assert found.run(ROOT) == ["started"]


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_a_count_that_cannot_be_recorded_says_so_and_still_serves_the_hub(
    hives: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    found = hives(root=1)
    monkeypatch.setattr(registry, "keep_slots", Mock(side_effect=RuntimeError("refused")))
    found.rig.admitter.count_waiting()
    monkeypatch.setattr(found.rig.admitter.view, "waiting", Mock(side_effect=AssertionError("counted again")))
    found.offer(PLAIN)
    assert found.run(ROOT) == ["held"]
    lines = capsys.readouterr().err
    assert "hub: kept root slots not recorded on the root hive: RuntimeError: refused" in lines
    assert "0 of 1 agents on the hive with 1 kept" in lines


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_a_root_hive_with_no_record_gets_none_from_the_count(hives: Any, capsys: pytest.CaptureFixture[str]) -> None:
    found = hives(hive_a=1)
    found.rig.admitter.count_waiting()
    assert registry.show(found.rig.redis, ROOT) is None
    assert capsys.readouterr().err == ""


@pytest.mark.feature("hive-spoke-leaves-offers-at-its-cap")
def test_a_waiting_expert_leaves_the_last_worker_slot_available_past_the_old_hold_limit(
    hives: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    found = hives(hive_a=2, hive_b=5)
    found.works("hive-a")
    expert_lineage.start(found.rig.store, SLUG, GOOD, "/missions/batch.md", "xhigh", "master@a1b2c3-0001", 1_000)
    found.offer(PLAIN)
    for elapsed in (0, expert_lineage.HOLD_MS - 1, expert_lineage.HOLD_MS):
        found.wall = 7_000 + elapsed
        registry.beat(found.rig.redis, "hive-a", {"heartbeat_at": found.wall})
        assert found.rig.admitter._full("hive-a", 0) == ""
    assert found.run("hive-a") == ["started"]
    assert found.run("hive-a") == ["held"]
    assert _refusals(capsys.readouterr().err) == ["2 of 2 agents on the hive"]


def _expert_waits(found: Hives) -> str:
    at, by = 1_000, "master@a1b2c3-0001"
    return expert_lineage.start(found.rig.store, SLUG, GOOD, "/missions/batch.md", "xhigh", by, at).id


def _refusals(said: str) -> list[str]:
    """Every refusal of a full hive its spokes and the hub wrote."""
    return re.findall(r"(?:refused: |no room \(max agents: )(\d+ of \d+ agents on the hive)", said)


def _refused_only_once_full(found: Hives, capsys: pytest.CaptureFixture[str], live: int = 1) -> None:
    registry.update(found.rig.redis, "hive-a", [f"max-agents={live}"])
    assert found.run("hive-a") == ["held"]
    assert _refusals(capsys.readouterr().err) == [f"{live} of {live} agents on the hive"]


def _legacy_expert_mark(found: Hives, cap: str = "48") -> None:
    _measured(found.rig, cap, 1)
    registry.keep_slots(found.rig.redis, "hive-a", 1, found.wall, registry.EXPERT_ROOM)
    found.offer(PLAIN)
    assert found.rig.admitter._full("hive-a", 0) == ""
    found.now += 30_000


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
@pytest.mark.parametrize("cap", ["48", "auto"])
def test_a_waiting_expert_does_not_stop_a_hive_from_taking_its_worker_offer(
    hives: Any, capsys: pytest.CaptureFixture[str], cap: str
) -> None:
    found = hives(hive_a=48, hive_b=5)
    _expert_waits(found)
    _legacy_expert_mark(found, cap)

    assert found.run("hive-a") == ["started"]
    _refused_only_once_full(found, capsys)
    assert found.run("hive-b") == ["empty"]


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_the_hub_clears_legacy_expert_room_while_workers_take_offers(
    hives: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    found = hives(hive_a=48)
    _expert_waits(found)
    _legacy_expert_mark(found)
    _measured(found.rig, "48", 2)

    found.rig.admitter.count_waiting()
    assert registry.slots_kept(registry.show(found.rig.redis, "hive-a") or {}, found.wall, registry.EXPERT_ROOM) == 0
    assert found.run("hive-a") == ["started"]
    _refused_only_once_full(found, capsys)


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_the_hub_keeps_worker_room_available_past_the_old_hold_limit(
    hives: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    found = hives(hive_a=48)
    _expert_waits(found)
    ends = found.wall + expert_lineage.HOLD_MS
    _legacy_expert_mark(found)
    while found.wall + registry.KEPT_SLOTS_MS // 2 < ends:
        found.wall += registry.KEPT_SLOTS_MS // 2
        registry.beat(found.rig.redis, "hive-a", {"heartbeat_at": found.wall})
        found.rig.admitter.count_waiting()

    assert found.rig.admitter._full("hive-a", 0) == ""
    found.wall = ends
    registry.beat(found.rig.redis, "hive-a", {"heartbeat_at": found.wall})
    found.rig.admitter.count_waiting()
    assert found.run("hive-a") == ["started"]
    _refused_only_once_full(found, capsys)


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_the_count_of_the_expert_room_starts_no_hold(hives: Any, capsys: pytest.CaptureFixture[str]) -> None:
    found = hives(hive_a=48)
    _expert_waits(found)
    _measured(found.rig, "48", 1)
    found.rig.admitter.count_waiting()

    assert found.rig.store.redis.keys("*expert-room-holds*") == []
    found.offer(PLAIN)
    assert found.run("hive-a") == ["started"]
    _refused_only_once_full(found, capsys)


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_a_legacy_expert_marker_never_excludes_a_worker(hives: Any, capsys: pytest.CaptureFixture[str]) -> None:
    found = hives(hive_a=48)
    _expert_waits(found)
    _legacy_expert_mark(found)

    found.wall += registry.KEPT_SLOTS_MS - 1
    assert found.rig.admitter._full("hive-a", 0) == ""
    found.wall += 1
    registry.beat(found.rig.redis, "hive-a", {"heartbeat_at": found.wall})
    assert found.run("hive-a") == ["started"]
    _refused_only_once_full(found, capsys)


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_worker_admission_stays_open_before_and_after_the_expert_is_seated(
    hives: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    found = hives(hive_a=48)
    lineage = _expert_waits(found)
    _legacy_expert_mark(found)
    assert found.rig.admitter._full("hive-a", 0) == ""
    name = found.rig.store.next_name(SLUG, "expert")
    expert = AgentRecord(name, "expert", lineage, seat=f"{lineage}@{SLUG}", started_at=2, hive="hive-a")
    found.rig.store.start_execution(SLUG, expert)

    assert found.run("hive-a") == ["started"]
    _refused_only_once_full(found, capsys, live=2)


@pytest.mark.feature("hive-spoke-leaves-offers-in-expert-room")
def test_a_failed_legacy_expert_mark_clear_does_not_refuse_a_worker(
    hives: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    found = hives(hive_a=48)
    _expert_waits(found)
    _measured(found.rig, "48", 1)
    monkeypatch.setattr(registry, "keep_slots", Mock(side_effect=RuntimeError("no store")))
    found.offer(PLAIN)

    assert found.run("hive-a") == ["started"]
    found.rig.admitter.count_waiting()
    registry.update(found.rig.redis, "hive-a", ["max-agents=1"])
    assert found.run("hive-a") == ["held"]
    lines = capsys.readouterr().err
    assert _refusals(lines) == ["1 of 1 agents on the hive"]
    assert lines.count("hub: kept expert room not recorded: RuntimeError: no store") == 1
