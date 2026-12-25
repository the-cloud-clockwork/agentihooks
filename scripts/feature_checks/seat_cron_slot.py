"""Live check that a seat cron whose text a joining master replaces keeps the slot it claimed, or the due time it
missed, asked of the installed code over a scheduler document held in memory."""

from typing import Any

SEAT = "slave@probe"
PENDING: dict[str, Any] = {"id": "claimed", "scheduled_at": 1.0, "slots": [], "delivered": []}


def _replaced(held: dict[str, Any]) -> list[dict[str, Any]]:
    """The open rows once the installed code gave a cron that held this another text."""
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.scheduler import commands
    from scripts.scheduler.core import Scheduler
    from scripts.swarm import seat_crons

    on = Scheduler(MemoryBus(BusConfig(backend="memory"), lambda: 0).state("probe"), namespace="probe")
    typed = seat_crons._typed(on)  # pyright: ignore[reportPrivateUsage]
    settle = seat_crons._settle  # pyright: ignore[reportPrivateUsage]
    cron = seat_crons.CRONS[0]

    def hold(row: dict[str, Any]) -> None:
        row.update(held)

    settle(on, SEAT, cron, "older text", [])
    for view in seat_crons.aimed(on, SEAT):
        typed.update(view["id"], hold)
    settle(on, SEAT, cron, "newer text", seat_crons.aimed(on, SEAT))
    rows: list[dict[str, Any]] = list(typed.document()["entries"].values())
    return [row for row in rows if row["state"] in commands.OPEN]


def kept() -> bool:
    """Whether one row with the newer text holds the claimed slot under its receipt, and one the missed due time."""
    claimed = [
        (row["payload"], row["state"], row.get("pending"))
        for row in _replaced({"state": "pending", "pending": PENDING})
    ]
    overdue = [(row["payload"], row["state"], row["due"]) for row in _replaced({"due": 1.0})]
    return claimed == [("newer text", "pending", PENDING)] and overdue == [("newer text", "active", 1.0)]
