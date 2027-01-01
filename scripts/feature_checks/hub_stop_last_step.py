"""Live check that a hub stop returns only after a clean up thread took its last step, the one that gives its lease back
after the clean up itself is done, played on a bus in memory."""

import io
import threading
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from typing import cast

NAME = "probe"
WAIT_S, LEFT_S = 10.0, 0.5


class _Stopped(threading.Event):
    """The stop mark of a hub, which a thread that finished its clean up reads only after the stop began."""

    def __init__(self) -> None:
        super().__init__()
        self.cleaned: threading.Thread | None = None
        self.last_step = threading.Event()

    def is_set(self) -> bool:
        if threading.current_thread() is self.cleaned:
            self.last_step.set()
            self.wait(WAIT_S)
            threading.Event().wait(LEFT_S)
        return super().is_set()


def joined() -> bool:
    """Whether the thread had ended and its lease was free when the stop returned."""
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.hub import lease
    from scripts.hub.registry import Reactor, Registry
    from scripts.hub.runner import HubRunner

    mark, threads = _Stopped(), list[threading.Thread]()

    def cleanup(_: Callable[[], bool]) -> None:
        mark.cleaned = threading.current_thread()
        threads.append(mark.cleaned)

    bus = cast(Bus, MemoryBus(BusConfig(backend="memory"), lambda: 0))
    loop = Reactor(NAME, "swarm.*.task.>", lambda _: None, singleton=True, poll=cleanup, background_poll=True)
    hub = HubRunner(bus, Registry([loop]), "probe-a")
    hub.stopped = mark
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            hub.run_once(timeout_ms=0)
            reached = mark.last_step.wait(WAIT_S)
            hub.stop()
            ended = [thread.is_alive() for thread in threads] == [False]
        found = lease.read(bus.state(lease.BUCKET), f"reactor.{NAME}")
        return reached and ended and found is not None and found.expires_ms == 0
    finally:
        mark.set()
        for thread in threads:
            thread.join(WAIT_S)
        bus.close()
