"""Live check that a standing timer whose start was lost runs again, asked of the installed code over a scheduler
document held in memory."""

from unittest import mock


def runs_again() -> bool:
    """Whether the pass starts a due cron left ready, and an install ends the old timer in the write that starts the
    new one."""
    from hooks.lifecycle import reinstall
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.scheduler.core import Scheduler
    from scripts.scheduler.slots import InboxSlot

    state = MemoryBus(BusConfig(backend="memory"), lambda: 0).state("probe")
    scheduler = Scheduler(state, namespace="probe")
    left = scheduler.cron(owner="probe", payload="probe", expression="* * * * *", now=0)
    left.timeout.connect(InboxSlot("probe"))  # pyright: ignore[reportUnknownMemberType]
    scheduler.run_due(now=3600)
    with (
        mock.patch.object(reinstall, "_scheduler", return_value=scheduler),
        mock.patch("scripts.scheduler.service.ensure_running"),
    ):
        reinstall.install_timer("python", "/probe")
        with mock.patch.object(state, "update", wraps=state.update) as written:
            reinstall.install_timer("python", "/probe")
    standing = [scheduler.get(entry_id).state for entry_id in reinstall.scheduled(scheduler)]
    return left.state == "active" and written.call_count == 1 and standing == ["active"]
