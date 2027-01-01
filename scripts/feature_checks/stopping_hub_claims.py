"""Live check that a hub that stops takes no claims lease and gives the one it holds back at once, asked of the
installed hub over a bus held in memory."""

import io
from contextlib import redirect_stderr, redirect_stdout
from typing import Any, cast

TTL_MS, NOW_MS = 15_000, 1_000_000


def given_back() -> bool:
    """Whether a late settle of a stopped hub leaves the lease alone, and a free hub that leaves has it given back."""
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.hub import lease, registry, runner
    from scripts.hub.free_hub import NAME, FreeHub

    installed = cast(Any, runner)
    bus = cast(Bus, MemoryBus(BusConfig(backend="memory"), lambda: 0))

    def clock() -> int:
        return NOW_MS

    def held(holder: str) -> bool:
        found = lease.read(bus.state(lease.BUCKET), NAME)
        return found is not None and found.holder == holder and found.expires_ms > NOW_MS

    def hub(holder: str, loops: list[registry.Reactor]) -> tuple[runner.HubRunner, FreeHub]:
        return (
            runner.HubRunner(bus, registry.Registry(loops), holder, clock, TTL_MS),
            FreeHub(bus, holder, TTL_MS, clock),
        )

    loop = registry.Reactor("probe", "swarm.*.task.>", lambda _: None, singleton=True)
    (busy, busy_claims), (free, free_claims) = hub("probe-a", [loop]), hub("probe-b", [])
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            busy.run_once(timeout_ms=0)
            worked = busy.at_work
            busy.stop()
            installed._settle_claims(busy, busy_claims)
            taken = held("probe-a")
            settler = runner.Interval(lambda: installed._settle_claims(free, free_claims), every=TTL_MS)
            installed._settle_claims(free, free_claims)
            kept = held("probe-b")
            settler.start()
            free.stop()
            installed._leave_claims(settler, free_claims)
        return worked and not taken and kept and not held("probe-b")
    finally:
        bus.close()
