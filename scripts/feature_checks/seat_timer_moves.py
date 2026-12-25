"""Live check that one shot timers aimed at a seat leave their computer for the list their swarm shares, each with its
own id and due time, asked of the installed code over scheduler documents held in memory. It delivers nothing."""

from typing import Any

from scripts.scheduler.slots import InboxSlot

SLUG = "probe"
DUE = (4_000_000_000.0, 4_000_000_060.0)


def moved() -> bool:
    """Whether two seat timers with one text both reach the shared list whole and leave their computer's list."""
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.scheduler import commands
    from scripts.scheduler.core import Scheduler
    from scripts.scheduler.lease import dispatch_lock
    from scripts.swarm import seat_crons

    state = MemoryBus(BusConfig(backend="memory"), lambda: 0).state(SLUG)
    host, shared = Scheduler(state, namespace="host"), Scheduler(state, namespace="shared")
    slug_of = seat_crons._seat_slug  # pyright: ignore[reportPrivateUsage]
    move = seat_crons._move  # pyright: ignore[reportPrivateUsage]
    made = {commands.add_timer(host, SLUG, InboxSlot(f"master@{SLUG}"), "one text", at=due)["id"]: due for due in DUE}
    rows: list[dict[str, Any]] = list(seat_crons._typed(host).document()["entries"].values())  # pyright: ignore[reportPrivateUsage]
    with dispatch_lock(state, host.name("entries")) as lease:
        for row in rows:
            if slug_of(row) == SLUG:
                move(host, shared, SLUG, row["id"], lease)
    found = {row["id"]: row["due"] for row in commands.entries(shared, "timer")}
    return found == made and not commands.entries(host, "timer")
