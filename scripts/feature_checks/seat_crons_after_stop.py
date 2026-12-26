"""Live check that a scheduler pass cancels the seat crons a stopped swarm still holds after a dead master's setup lock
ran out and keeps those of a running one, asked of the installed code over documents held in memory. It delivers
nothing."""

import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from scripts.scheduler.slots import InboxSlot

YEARLY = "10 0 2 12 *"
STATES = {"ended": "stopped", "live": "running"}


def cancelled() -> bool:
    """Whether one pass leaves the stopped swarm no cron and the running one its own."""
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.scheduler import commands
    from scripts.scheduler.core import Scheduler
    from scripts.scheduler.lease import LEASE_SECONDS, acquire
    from scripts.swarm import seat_crons

    state = MemoryBus(BusConfig(backend="memory"), lambda: 0).state("probe")
    host = Scheduler(state, namespace="host")
    shared = {slug: Scheduler(state, namespace=slug) for slug in STATES}
    for slug, on in shared.items():
        commands.add_cron(on, "probe", InboxSlot(f"master@{slug}"), "probe", expression=YEARLY)
        acquire(state, on.name(seat_crons.LOCK), now=time.time() - LEASE_SECONDS)

    def serves_both(kept: dict[str, Any]) -> None:
        kept[seat_crons.SERVED] = dict.fromkeys(STATES, True)

    seat_crons._typed(host).change(serves_both)  # pyright: ignore[reportPrivateUsage]

    def config(slug: str) -> SimpleNamespace:
        return SimpleNamespace(state=STATES[slug])

    def document(store: Mock, slug: str) -> Scheduler:
        return shared[slug]

    with patch.multiple(
        seat_crons, swarm_store=Mock(return_value=Mock(config=config)), document=document, _alarm=Mock()
    ):
        seat_crons.serve(host)
    return [len(commands.entries(shared[slug], "cron")) for slug in STATES] == [0, 1]
