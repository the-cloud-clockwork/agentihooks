"""Has the hub drop the old parts of split records and of large state values every ten minutes."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.hub import lease
from scripts.hub.registry import Reactor

if TYPE_CHECKING:
    from scripts.events.nats import NatsBus


class RecordSweep:
    def __init__(self, bus: Bus, clock: lease.Clock = lease.wall_ms) -> None:
        self._bus = bus
        self._clock = clock
        self._due = 0
        self._sweeps: Any = None

    def reactor(self) -> Reactor:
        return Reactor("record-sweep", "swarm.*.record-sweep.requested", lambda _: None, singleton=True, poll=self.poll)

    def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
        now = self._clock()
        if now < self._due or BusConfig.from_environ().backend != "nats" or not guard():
            return
        from scripts.events import nats_sweep
        from scripts.inbox import record_sweep

        self._due = now + int(record_sweep.EVERY_S * 1000)
        self._sweeps = self._sweeps or record_sweep.Sweeps(record_sweep.hub_sweepers)
        self._sweeps.run(guard)
        nats_sweep.sweep(cast("NatsBus", self._bus), guard)
