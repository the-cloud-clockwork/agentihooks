"""Live check that the host guard, the master login check, the swarm tick and the operator terminal write a timer and
its target at once, asked of the installed code over a scheduler document held in memory."""

from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

TIMERS = 6


def written_at_once() -> bool:
    """Whether each maker leaves one running timer with its target and changes none after the write that made it."""
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.host_guard import sync
    from scripts.routing import login_schedule
    from scripts.scheduler import commands
    from scripts.scheduler.core import Scheduler
    from scripts.swarm import scheduled_tick
    from scripts.swarm_v2.herdr import operator_setup

    scheduler = Scheduler(MemoryBus(BusConfig(backend="memory"), lambda: 0).state("probe"), namespace="probe")
    with (
        TemporaryDirectory() as name,
        redirect_stderr(StringIO()),
        mock.patch.object(sync, "_scheduler", return_value=scheduler),
        mock.patch.object(login_schedule, "Scheduler", return_value=scheduler),
        mock.patch("scripts.scheduler.service.ensure_running"),
        mock.patch.object(scheduler, "update") as later,
    ):
        for _ in range(2):
            sync.install(Path(name), enable=True)
            login_schedule.reconcile()
            scheduled_tick.ensure(scheduler)
            operator_setup.schedule(Path(name), scheduler)
    rows = [*commands.entries(scheduler, "cron"), *commands.entries(scheduler, "interval")]
    running = [row for row in rows if row["state"] == "active" and len(row["targets"]) == 1]
    return len(rows) == len(running) == TIMERS and not later.called
