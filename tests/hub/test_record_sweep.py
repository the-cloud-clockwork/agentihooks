from collections.abc import Callable
from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.hub import registry
from scripts.hub.record_sweep import RecordSweep

pytestmark = pytest.mark.unit


@pytest.mark.feature("swarm-record-sweep")
def test_the_hub_sweeps_every_ten_minutes_while_it_holds_the_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.inbox import record_sweep

    ran: list[Callable[[], bool]] = []

    class Noted:
        def __init__(self, opened: Any) -> None:
            assert opened is record_sweep.hub_sweepers

        def run(self, may_go_on: Callable[[], bool]) -> None:
            ran.append(may_go_on)

    def holds() -> bool:
        return True

    monkeypatch.setattr(record_sweep, "Sweeps", Noted)
    now = [1_000]
    reactor = RecordSweep(lambda: now[0]).reactor()
    poll = reactor.poll
    assert poll is not None and reactor.singleton
    monkeypatch.setenv("AGENTIHOOKS_BUS", "memory")
    poll(holds)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    poll(lambda: False)
    assert ran == []
    for later in (0, 599_999, 1):
        now[0] += later
        poll(holds)
    assert ran == [holds, holds]


@pytest.mark.feature("swarm-record-sweep")
def test_the_sweep_runs_in_the_hubs_detached_lane() -> None:
    assert "record-sweep" in registry.configured(open_bus(BusConfig())).detached
