"""Live check that a timer or stopwatch added by command is stored with its target and its start at once, asked of the
installed code over a scheduler document held in memory."""

from unittest import mock


def written_at_once() -> bool:
    """Whether each add answers a running schedule with its target and changes none after the write that made it."""
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.scheduler import commands
    from scripts.scheduler.core import Scheduler
    from scripts.scheduler.slots import BroadcastSlot

    scheduler = Scheduler(MemoryBus(BusConfig(backend="memory"), lambda: 0).state("probe"), namespace="probe")
    slot = BroadcastSlot("probe")
    with mock.patch.object(scheduler, "update") as later:
        added = [
            commands.add_timer(scheduler, "probe", slot, "probe", delay=60, now=0),
            commands.add_timer(scheduler, "probe", slot, "probe", at=60, now=0),
            commands.start_stopwatch(scheduler, "probe", slot, "probe", limit=60, now=0),
        ]
    target = [{"kind": "broadcast", "channel": "probe"}]
    running = all((row["state"], row["due"], row["targets"]) == ("active", 60, target) for row in added)
    return running and not later.called
