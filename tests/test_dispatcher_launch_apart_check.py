"""The fresh session check that a dispatcher starts in a process of its own, apart from the tick pass."""

from typing import Any

import pytest

from scripts.feature_checks import dispatcher_launch_apart
from scripts.swarm import dispatch_seat, fresh_proof, launch_lines, seat_launch

SEAT_LAUNCH_SPAWN = True

pytestmark = pytest.mark.unit


@pytest.mark.feature("dispatch-seat-launch-detached")
@pytest.mark.parametrize(
    "fault", ["", "in the pass", "waited for", "beside a reservation", "over another", "not tried again"]
)
def test_the_dispatcher_check_needs_a_launch_apart_from_the_pass(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    start = seat_launch.start

    def in_the_pass(*args: Any) -> list[str]:
        dispatch_seat.seat_spawn.place(*args)
        return start(*args)

    def waited_for(*args: Any) -> list[str]:
        actions = start(*args)
        vars(seat_launch)["subprocess"].Popen.return_value.wait()
        return actions

    def over_another(slug: str, config: Any, store: Any, *rest: Any) -> list[str]:
        store.redis.set.side_effect = None
        return start(slug, config, store, *rest)

    if fault == "over another":
        monkeypatch.setattr(seat_launch, "start", over_another)
    elif fault == "in the pass":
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
    assert dispatcher_launch_apart.apart() is not bool(fault)
    assert fresh_proof._observe("dispatcher-launch-apart") is not bool(fault)
