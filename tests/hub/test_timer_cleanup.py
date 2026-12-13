import pytest

from scripts.events.bus import Bus
from scripts.hub import registry, runner
from tests.hub import test_timers

pytestmark = pytest.mark.unit


@pytest.mark.feature("timer-test-hub-cleanup")
def test_timer_guard_test_ends_its_detached_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    original = runner.HubRunner
    hubs: list[runner.HubRunner] = []

    def create(bus: Bus, declared: registry.Registry, holder: str, clock: test_timers.Clock) -> runner.HubRunner:
        hub = original(bus, declared, holder, clock)
        hubs.append(hub)
        return hub

    monkeypatch.setattr(runner, "HubRunner", create)
    try:
        test_timers.test_timer_callbacks_receive_the_current_lease_guard(monkeypatch)
        assert len(hubs) == 1
        hub = hubs[0]
        assert hub.stopped.is_set()
        assert hub._detacher is not None
        assert not hub._detacher.is_alive()
    finally:
        for hub in hubs:
            hub.stop()
