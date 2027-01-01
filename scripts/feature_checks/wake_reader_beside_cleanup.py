"""Live check that the hub's inbox wake reader takes its next event while its clean up still runs and that a stop waits
for that clean up, played on a bus in memory with a clean up that lasts until the stop."""

import io
import threading
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from typing import Any, cast
from unittest.mock import MagicMock, patch

BEGUN_S, HELD_S, LEFT_S = 10.0, 2.0, 0.05


def kept_up() -> bool:
    """Whether both events were handled before the clean up ended and the stop returned after it."""
    from scripts.events import memory
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.hub import lease
    from scripts.hub.inbox_wake import InboxWake
    from scripts.hub.registry import Registry
    from scripts.hub.runner import HubRunner

    bus = cast(Bus, memory.open_bus(BusConfig()))
    seen: list[str] = []
    begun = threading.Event()
    wake = InboxWake(bus, store=MagicMock(), ledger=MagicMock(), herdr=MagicMock())

    def cleanup(guard: Callable[[], bool]) -> None:
        begun.set()
        hub.stopped.wait(HELD_S)
        threading.Event().wait(LEFT_S)
        seen.append("cleaned")

    def handled(event: Envelope) -> None:
        seen.append(event.key)

    def arrives(key: str) -> None:
        event = Envelope(key, "inbox.wake", "probe", "inbox-wake", key, 1, lease.wall_ms(), "sender", {})
        bus.events.publish("swarm.probe.inbox-wake.requested", event)
        hub.run_once(timeout_ms=0)

    with patch.object(wake, "flush", cleanup):
        reactor = replace(wake.reactor(), handler=handled)
    hub: Any = HubRunner(bus, Registry([reactor]), "probe")
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            arrives("first")
            started = begun.wait(BEGUN_S)
            arrives("second")
            hub.stop()
            return started and seen == ["first", "second", "cleaned"]
    finally:
        hub.stopped.set()
        bus.close()
