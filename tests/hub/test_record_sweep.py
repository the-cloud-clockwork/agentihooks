from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.hub import registry
from scripts.hub.record_sweep import RecordSweep
from scripts.hub.runner import HubRunner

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

    parts: list[Callable[[], bool]] = []
    monkeypatch.setattr(record_sweep, "Sweeps", Noted)
    monkeypatch.setattr("scripts.events.nats_sweep.sweep", lambda bus, may_go_on: parts.append(may_go_on))
    now = [1_000]
    reactor = RecordSweep(open_bus(BusConfig()), lambda: now[0]).reactor()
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
    assert ran == parts == [holds, holds]


@pytest.mark.feature("state-part-sweep")
def test_of_two_hubs_side_by_side_one_sweeps(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.inbox import record_sweep

    swept: list[str] = []
    bus = open_bus(BusConfig())

    def hub(name: str) -> HubRunner:
        reactor = RecordSweep(bus, lambda: 1_000).reactor()
        return HubRunner(bus, registry.Registry([reactor]), name, lambda: 1_000)

    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setattr(record_sweep, "Sweeps", MagicMock())
    monkeypatch.setattr("scripts.events.nats_sweep.sweep", lambda *_: swept.append("swept"))
    first, second = hub("first"), hub("second")
    assert first.run_once(timeout_ms=0) == {"record-sweep": []}
    assert second.run_once(timeout_ms=0) == {"record-sweep": ["standby"]}
    assert swept == ["swept"]


@pytest.mark.feature("swarm-record-sweep")
def test_the_sweep_runs_in_the_hubs_detached_lane() -> None:
    assert "record-sweep" in registry.configured(open_bus(BusConfig())).detached
