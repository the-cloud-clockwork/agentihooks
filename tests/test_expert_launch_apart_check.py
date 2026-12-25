"""The fresh session check that an expert starts in a process of its own, apart from the tick pass."""

from typing import Any

import pytest

from scripts.feature_checks import expert_launch_apart
from scripts.swarm import fresh_proof, launch_lines, seat_launch, seat_spawn

SEAT_LAUNCH_SPAWN = True

pytestmark = pytest.mark.unit


@pytest.mark.feature("expert-seat-launch-detached")
@pytest.mark.parametrize("fault", ["", "in the pass", "waited for", "beside a reservation", "not tried again"])
def test_the_expert_check_needs_a_launch_apart_from_the_pass(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    start = seat_launch.start

    def in_the_pass(*args: Any) -> list[str]:
        seat_spawn.place_seat(*args)
        return start(*args)

    def waited_for(*args: Any) -> list[str]:
        actions = start(*args)
        vars(seat_launch)["subprocess"].Popen.return_value.wait()
        return actions

    if fault == "in the pass":
        monkeypatch.setattr(seat_launch, "start", in_the_pass)
    elif fault == "waited for":
        monkeypatch.setattr(seat_launch, "start", waited_for)
    elif fault == "beside a reservation":
        monkeypatch.setattr(seat_launch, "reserved", lambda store, slug: set())
    elif fault == "not tried again":
        told = launch_lines.reporting
        monkeypatch.setattr(
            launch_lines, "reporting", lambda store, slug, lane, work: told(store, slug, lane, lambda: [])
        )
    assert expert_launch_apart.apart() is not bool(fault)
    assert fresh_proof._observe("expert-launch-apart") is not bool(fault)
