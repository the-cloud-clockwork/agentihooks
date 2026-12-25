"""Live check that loops split between two hubs come back to one of them within a minute, asked of the installed hub
over a bus held in memory and a clock moved by hand."""

import io
from contextlib import redirect_stderr, redirect_stdout
from typing import cast

LOOPS = tuple(f"probe-{number:02d}" for number in range(18))
MOVED = LOOPS[:5]
TTL_MS = 15_000
STEP_MS = 5_000
STEPS = 12


def one_home() -> bool:
    """Whether five of 18 leases that ran out at one hub and went to the other are back, and the other hub is free."""
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.hub import lease, registry, runner
    from scripts.hub.free_hub import FreeHub

    now = TTL_MS

    def clock() -> int:
        return now

    bus = cast(Bus, MemoryBus(BusConfig(backend="memory"), lambda: 0))
    store = bus.state(lease.BUCKET)
    loops = [registry.Reactor(name, "swarm.*.task.>", lambda _: None, singleton=True) for name in LOOPS]
    hubs = [
        (runner.HubRunner(bus, registry.Registry(loops), holder, clock, TTL_MS), FreeHub(bus, holder, TTL_MS, clock))
        for holder in ("probe-a", "probe-b")
    ]
    (home, _), (other, _) = hubs

    def held(holder: str) -> set[str]:
        found = {name: lease.read(store, f"reactor.{name}") for name in LOOPS}
        return {name for name, state in found.items() if state and state.holder == holder and state.expires_ms > now}

    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        home.run_once(timeout_ms=0)
        for name in MOVED:
            entry = store.get(f"reactor.{name}")
            if entry is None:
                return False
            store.update(entry.key, lease.LeaseState("probe-a", now - 1).encode(), entry.revision)
        for hub in (other, home):
            hub.run_once(timeout_ms=0)
        split = held("probe-b") == set(MOVED)
        for _ in range(STEPS):
            now += STEP_MS
            for hub, free in hubs:
                hub.renew()
                hub.run_once(timeout_ms=0)
                runner._settle_claims(hub, free)  # pyright: ignore[reportPrivateUsage]
        free_hub = lease.read(store, "claims")
        ended = held("probe-a") == set(LOOPS) and free_hub is not None and free_hub.holder == "probe-b"
        for hub, _ in hubs:
            hub.stop()
    return split and ended
