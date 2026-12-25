"""Live check that a hub renews all the leases it holds side by side, asked of the installed hub over a bus held in
memory: each renewal waits between its read and its write until every other one stands there too."""

import io
import threading
from contextlib import redirect_stdout, suppress
from typing import cast

LEASES = 18
MEET_S = 3.0
TTL_MS = 15_000
LATER_MS = 5_000


def together() -> bool:
    """Whether the renewals of 18 held leases meet inside one pass and each lease ends it with a whole new life."""
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.hub import lease, registry, runner

    meeting = threading.Barrier(LEASES)
    renewing = threading.Event()

    def clock() -> int:
        if not renewing.is_set():
            return 0
        with suppress(threading.BrokenBarrierError):
            meeting.wait(MEET_S)
        return LATER_MS

    bus = cast(Bus, MemoryBus(BusConfig(backend="memory"), lambda: 0))
    names = [f"probe-{number:02d}" for number in range(LEASES)]
    reactors = [registry.Reactor(name, "swarm.*.task.>", lambda _: None, singleton=True) for name in names]
    hub = runner.HubRunner(bus, registry.Registry(reactors), "probe", clock, TTL_MS)
    with redirect_stdout(io.StringIO()):
        hub.run_once(timeout_ms=0)
        renewing.set()
        hub.renew()
    store = bus.state(lease.BUCKET)
    kept = [lease.read(store, f"reactor.{name}") for name in names]
    hub.stop()
    return not meeting.broken and kept == [lease.LeaseState("probe", LATER_MS + TTL_MS)] * LEASES
