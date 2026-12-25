import threading

import pytest

from scripts.events.bus import Bus
from scripts.hub import registry, runner
from tests.hub import test_timers

pytestmark = pytest.mark.unit


@pytest.mark.feature("timer-test-hub-cleanup")
def test_timer_guard_test_stops_its_hub_and_leaves_no_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    original = runner.HubRunner
    hubs: list[runner.HubRunner] = []

    def create(
        bus: Bus, declared: registry.Registry, holder: str, clock: test_timers.Clock, detach: bool = True
    ) -> runner.HubRunner:
        hub = original(bus, declared, holder, clock, detach=detach)
        hubs.append(hub)
        return hub

    monkeypatch.setattr(runner, "HubRunner", create)
    before = set(threading.enumerate())
    try:
        test_timers.test_timer_callbacks_receive_the_current_lease_guard(monkeypatch)
        assert len(hubs) == 1
        assert hubs[0].stopped.is_set()
        assert set(threading.enumerate()) <= before
    finally:
        for hub in hubs:
            hub.stop()
