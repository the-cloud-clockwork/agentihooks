from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import dispatch_seat, fresh_proof, seat_launch, seat_spawn
from scripts.swarm.profile_choice import ProfileDecision
from tests.hive.test_controller_launch import setup
from tests.hive.test_local_overflow import fill_anton, hybrid, workstation
from tests.swarm.test_dispatch_seat import NOW, SLUG, doc, priority, run, swarm
from tests.swarm.test_expert_live_room import OnHives
from tests.swarm.test_host_gate import _decide
from tests.swarm.test_tick import FakeRuntime

pytestmark = pytest.mark.unit
_fixtures = (setup,)
STARTED = "dispatcher launch started"
CHECK = "dispatch-live-room"


@pytest.fixture(autouse=True)
def launch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(seat_launch, "start", lambda *given: [STARTED])


@pytest.mark.feature("dispatcher-launch-live-hive-room")
def test_a_stored_room_of_zero_starts_the_dispatcher_a_hive_has_a_place_for() -> None:
    store = swarm()
    _decide(store, 0, slug=SLUG, granted_at=NOW)
    assert run(store, OnHives(), doc(priority())) == [STARTED]


def fenced(setup: Any, monkeypatch: pytest.MonkeyPatch, deployment: str, room: int) -> Any:
    runtime = hybrid(setup, monkeypatch, deployment)
    setup.herdr._profile_decision.return_value = ProfileDecision("dispatcher", "task", "dispatcher")
    setup.store.update("fixture", state="running", autonomy="full")
    _decide(setup.store, room, slug="fixture", granted_at=NOW)
    return runtime


def go(setup: Any, runtime: Any) -> list[str]:
    return dispatch_seat.run("fixture", setup.store.config("fixture"), setup.store, runtime, doc(priority()), NOW)


@pytest.mark.parametrize("deployment", ["compose", "hybrid"])
@pytest.mark.feature("dispatcher-launch-live-hive-room")
def test_the_controller_starts_the_dispatcher_on_the_live_room_of_a_hive(
    setup: Any, monkeypatch: pytest.MonkeyPatch, deployment: str
) -> None:
    assert go(setup, fenced(setup, monkeypatch, deployment, 0)) == [STARTED]


@pytest.mark.parametrize("room", [0, 9])
@pytest.mark.feature("dispatcher-launch-live-hive-room")
def test_full_hives_hold_the_dispatcher_whatever_the_stored_room_says(
    setup: Any, monkeypatch: pytest.MonkeyPatch, room: int
) -> None:
    runtime = fenced(setup, monkeypatch, "compose", room)
    fill_anton(setup)
    [line] = go(setup, runtime)
    assert line.startswith("no hive for dispatch has room")


@pytest.mark.parametrize("room,starts", [(0, False), (10, True)])
@pytest.mark.feature("dispatcher-launch-live-hive-room")
def test_a_dispatcher_no_hive_has_room_for_follows_the_live_room_of_this_machine(
    setup: Any, monkeypatch: pytest.MonkeyPatch, room: int, starts: bool
) -> None:
    runtime = fenced(setup, monkeypatch, "hybrid", 0)
    fill_anton(setup)
    workstation(monkeypatch, room)
    lines = go(setup, runtime)
    assert (lines == [STARTED]) is starts
    if not starts:
        assert "and the local machine runs 0 of its 0 agents" in lines[0]


@pytest.mark.parametrize(
    "refusal,full,reason",
    [("placement refused", False, "placement refused"), ("", True, "no session slot for the dispatcher")],
)
@pytest.mark.feature("dispatcher-launch-live-hive-room")
def test_other_waits_still_hold_a_dispatcher_placed_on_hives(refusal: str, full: bool, reason: str) -> None:
    store = swarm()
    _decide(store, 0, slug=SLUG, granted_at=NOW)
    [line] = run(store, OnHives(refusal, full), doc(priority()))
    assert line.startswith(reason)


@pytest.mark.feature("dispatcher-launch-live-hive-room")
def test_a_swarm_without_hives_still_waits_on_the_stored_room() -> None:
    store = swarm()
    _decide(store, 0, slug=SLUG, granted_at=NOW)
    [line] = run(store, FakeRuntime(), doc(priority()))
    assert line.startswith("holding the dispatcher spawn: host memory room 0")


@pytest.mark.feature("dispatcher-launch-live-hive-room")
def test_the_registered_check_passes() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("dispatcher-launch-live-hive-room")
def test_the_check_refuses_a_launch_that_asks_the_stored_room_beside_a_hive() -> None:
    native = dispatch_seat.run

    def asks(slug: str, config: Any, store: Any, runtime: Any, found: dict[str, Any], now: int) -> list[str]:
        blind = SimpleNamespace(has_capacity=runtime.has_capacity, placement_refusal=runtime.placement_refusal)
        return native(slug, config, store, blind, found, now)

    with patch.object(dispatch_seat, "run", asks):
        assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.parametrize("wait", ["placed_elsewhere", "no_slot"])
@pytest.mark.feature("dispatcher-launch-live-hive-room")
def test_the_check_refuses_a_launch_that_lost_another_wait(wait: str) -> None:
    with patch.object(seat_spawn, wait, return_value=""):
        assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("dispatcher-launch-live-hive-room")
def test_the_check_refuses_a_launch_that_lost_the_host_hold() -> None:
    native = dispatch_seat.run

    def ignores_host(slug: str, config: Any, store: Any, runtime: Any, found: dict[str, Any], now: int) -> list[str]:
        runtime.hive_launch = object()
        return native(slug, config, store, runtime, found, now)

    with patch.object(dispatch_seat, "run", ignores_host):
        assert not fresh_proof.CHECKS[CHECK]()
