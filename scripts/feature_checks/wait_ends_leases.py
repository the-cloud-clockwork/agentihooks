"""Live check that a wait end with a slow event leaves no other wait ends lease without a holder, asked of the
installed hub's own registry over a bus held in memory."""

import io
import threading
from contextlib import redirect_stdout
from dataclasses import replace
from time import monotonic, sleep
from typing import cast

BUSY = "wait-ends-merged"
NAMES = frozenset(
    {BUSY, "wait-ends-closed", "wait-ends-dequeued", "wait-ends-checks", "task-wait-ends", "reply-wait-ends"}
)
BEGUN_S = 10.0
TAKEN_S = 10.0


def taken() -> bool:
    """Whether every wait ends lease has a holder while the first wait end is still at its event."""
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.events.memory import MemoryBus
    from scripts.hub import lease, registry, runner

    working, done = threading.Event(), threading.Event()

    def slow(_: object) -> None:
        working.set()
        done.wait(BEGUN_S + TAKEN_S)

    def quick(_: object) -> None:
        return

    bus = cast(Bus, MemoryBus(BusConfig(backend="memory"), lambda: 0))
    declared = registry.configured(bus)
    ends = [
        replace(reactor, handler=slow if reactor.name == BUSY else quick)
        for reactor in declared
        if reactor.name in NAMES
    ]
    groups = registry.Registry(
        [reactor for reactor in ends if reactor.name not in declared.own_loop | declared.detached],
        own_loop=[reactor for reactor in ends if reactor.name in declared.own_loop],
        detached=[reactor for reactor in ends if reactor.name in declared.detached],
    )
    hub = runner.HubRunner(bus, groups, "probe", lambda: 0)
    data: dict[str, object] = {}
    bus.events.publish("swarm.s.pull.merged", Envelope("e1", "pull.merged", "s", "pull", "1", 1, 0, "probe", data))
    store = bus.state(lease.BUCKET)

    def free() -> set[str]:
        return {name for name in NAMES if lease.read(store, f"reactor.{name}") is None}

    with redirect_stdout(io.StringIO()):
        serving = threading.Thread(target=hub.run_once, kwargs={"timeout_ms": 0}, daemon=True)
        serving.start()
        try:
            at_work = working.wait(BEGUN_S)
            deadline = monotonic() + TAKEN_S
            while free() and monotonic() < deadline:
                sleep(0.01)
            left = free()
        finally:
            done.set()
            serving.join(BEGUN_S)
            hub.stop()
    return at_work and {reactor.name for reactor in ends} == NAMES and not left
