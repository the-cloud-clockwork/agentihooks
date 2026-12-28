"""An expert launch placed on a hive follows the live rooms of the hives; the host room stored with the last quota
decision holds it only in a swarm that starts its agents without hives."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import expert_lineage, expert_seat, fresh_proof, seat_launch, seat_spawn
from scripts.swarm.profile_choice import ProfileDecision
from scripts.swarm.store import RedisStore
from tests.hive.test_controller_launch import setup
from tests.hive.test_local_overflow import fill_anton, hybrid, workstation
from tests.swarm.expert_fixture import MASTER, started, store
from tests.swarm.test_expert_mission import GOOD
from tests.swarm.test_host_gate import _decide
from tests.swarm.test_tick import FakeRuntime

pytestmark = pytest.mark.unit
_fixtures = (setup, store)

NOW = 1_800_000_000_000
STARTED = "started the expert"
NO_SLOT = "no session slot for the expert of lineage expert-1, waiting"
FULL = "no hive for expert has room"
CHECK = "expert-live-room"


class OnHives(FakeRuntime):
    """A runtime that places on hives and answers a launch with the refusal it was given."""

    def __init__(self, refusal: str = "", full: bool = False) -> None:
        super().__init__(full=full)
        self.hive_launch, self.elsewhere = object(), refusal

    def placement_refusal(self, lane: str, task: dict[str, str]) -> str:
        return self.elsewhere


def go(found: RedisStore, runtime: Any, slug: str = "sw") -> list[str]:
    return expert_seat.run(slug, found.config(slug), found, runtime, NOW)


def fenced(setup: Any, monkeypatch: pytest.MonkeyPatch, deployment: str, room: int) -> Any:
    """The controller's runtime over one hive with two free places, a waiting lineage and that stored host room."""
    runtime = hybrid(setup, monkeypatch, deployment)
    setup.herdr._profile_decision.return_value = ProfileDecision("expert", "task", "expert")
    expert_lineage.start(setup.store, "fixture", GOOD, "/missions/batch.md", "xhigh", MASTER, 1_000)
    _decide(setup.store, room, slug="fixture", granted_at=NOW)
    monkeypatch.setattr(seat_launch, "start", lambda *given: [STARTED])
    return runtime


@pytest.mark.feature("expert-launch-live-hive-room")
def test_a_stored_room_of_zero_starts_the_expert_a_hive_has_a_place_for(store: RedisStore) -> None:
    started(store)
    _decide(store, 0, granted_at=NOW)
    runtime = OnHives()
    [line] = go(store, runtime)
    [expert] = [agent for agent in store.agents("sw") if agent.lane == "expert"]
    assert line == f"spawned expert {expert.name} on lineage expert-1 as its expert number 1"
    assert runtime.spawned == [("expert", expert.name, "expert-1")]
    assert expert_lineage.launch_waits(store, "sw") == {}


@pytest.mark.feature("expert-launch-live-hive-room")
@pytest.mark.parametrize("deployment", ["compose", "hybrid"])
def test_the_controller_starts_the_expert_on_the_live_room_of_a_hive(
    setup: Any, monkeypatch: pytest.MonkeyPatch, deployment: str
) -> None:
    assert go(setup.store, fenced(setup, monkeypatch, deployment, 0), "fixture") == [STARTED]


@pytest.mark.feature("expert-launch-live-hive-room")
@pytest.mark.parametrize("room", [0, 9])
def test_full_hives_hold_the_expert_whatever_the_stored_room_says(
    setup: Any, monkeypatch: pytest.MonkeyPatch, room: int
) -> None:
    runtime = fenced(setup, monkeypatch, "compose", room)
    fill_anton(setup)
    [line] = go(setup.store, runtime, "fixture")
    assert line.startswith(FULL)
    assert expert_lineage.launch_waits(setup.store, "fixture")["expert-1"]["reason"].startswith(FULL)


@pytest.mark.feature("expert-launch-live-hive-room")
@pytest.mark.parametrize(("cpus", "starts"), [(10, True), (1, False)])
def test_an_expert_no_hive_has_room_for_follows_the_live_room_of_this_machine(
    setup: Any, monkeypatch: pytest.MonkeyPatch, cpus: int, starts: bool
) -> None:
    runtime = fenced(setup, monkeypatch, "hybrid", 0)
    fill_anton(setup)
    workstation(monkeypatch, cpus)
    [line] = go(setup.store, runtime, "fixture")
    assert (line == STARTED) is starts
    assert line.startswith(FULL) is not starts


@pytest.mark.feature("expert-launch-live-hive-room")
@pytest.mark.parametrize(
    ("runtime", "reason"),
    [(OnHives(refusal="no live hive takes expert"), "no live hive takes expert"), (OnHives(full=True), NO_SLOT)],
    ids=["placement", "slot"],
)
def test_the_other_waits_still_hold_an_expert_placed_on_hives(store: RedisStore, runtime: OnHives, reason: str) -> None:
    started(store)
    assert go(store, runtime) == [reason]
    assert runtime.spawned == []


@pytest.mark.feature("expert-launch-live-hive-room")
def test_a_swarm_without_hives_still_waits_on_the_stored_room(store: RedisStore) -> None:
    started(store)
    _decide(store, 0, granted_at=NOW)
    runtime = FakeRuntime()
    [line] = go(store, runtime)
    assert line.startswith("holding the expert of lineage expert-1 spawn: host memory room 0")
    assert runtime.spawned == []


@pytest.mark.feature("expert-launch-live-hive-room")
def test_the_registered_check_passes() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("expert-launch-live-hive-room")
def test_the_check_refuses_a_launch_that_asks_the_stored_room_beside_a_hive() -> None:
    native = expert_seat._hold

    def asks(slug: str, config: Any, store: Any, runtime: Any, lineage: Any, now_ms: int) -> str:
        blind = SimpleNamespace(has_capacity=runtime.has_capacity, placement_refusal=runtime.placement_refusal)
        return native(slug, config, store, blind, lineage, now_ms)

    with patch.object(expert_seat, "_hold", asks):
        assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("expert-launch-live-hive-room")
@pytest.mark.parametrize("wait", ["placed_elsewhere", "no_slot"])
def test_the_check_refuses_a_launch_that_lost_another_wait(wait: str) -> None:
    with patch.object(seat_spawn, wait, return_value=""):
        assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("expert-launch-live-hive-room")
def test_the_check_refuses_a_launch_that_waits_on_nothing() -> None:
    with patch.object(expert_seat, "_hold", return_value=""):
        assert not fresh_proof.CHECKS[CHECK]()
