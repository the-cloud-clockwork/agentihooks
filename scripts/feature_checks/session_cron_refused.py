"""Live check that the installed session cron guard refuses the recurring schedule of every swarm seat, a master seat
taken by hand and both kinds of quick swarm seat included, and leaves a session outside any swarm its own. The calls are
only judged, never run."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

CALL = {"cron": "0 * * * *", "recurring": True, "prompt": "check in"}
KINDS = ("master", "slave", "engineer", "expert")
NAME = "AGENTIHOOKS_AGENT_NAME"
PANE = "HERDR_PANE_ID"
SEAT = "AGENTIHOOKS_QUICK_SEAT"
FOLDER = "AGENTIHOOKS_QUICK_DIR"
OWN = (NAME, PANE, SEAT, FOLDER)
QUICK = "quick-abc12345"
ADVICE = "agentihooks cron add"


def _refused(session: str, advice: str = ADVICE, **environ: str) -> bool:
    from hooks.context import session_cron_guard

    with mock.patch.dict(os.environ, {**dict.fromkeys(OWN, ""), **environ}):
        told = session_cron_guard.refusal({"session_id": session, "tool_name": "CronCreate", "tool_input": CALL})
    return advice in str(told)


def _quick(home: str) -> bool:
    """Whether a quick master, known by its pane, and a quick worker, known by its launch variables, are each told the
    seat cron of their own address, and that address reaches their quick swarm."""
    from scripts.quick import paths, registry
    from scripts.scheduler import commands
    from scripts.scheduler.slots import QuickSlot

    folder = Path(home) / QUICK
    seats = tuple(
        registry.Seat(place, seat, f"probe:{seat}", "claude", f"{QUICK}-{seat}")
        for place, seat in enumerate(("master", "eng-1"), 1)
    )
    registry.save(folder, registry.Swarm(QUICK, home, seats))
    paths.register(os.environ, QUICK, folder)
    worker = {NAME: seats[1].name, SEAT: seats[1].seat, FOLDER: str(folder)}
    try:
        reached = all(isinstance(commands.target_slot("seat", f"{seat.seat}@{QUICK}"), QuickSlot) for seat in seats)
    except commands.CommandError:
        return False
    master = _refused("quick", f"--seat master@{QUICK} ", **{PANE: "probe:master"})
    return reached and master and _refused("quick", f"--seat eng-1@{QUICK} ", **worker)


def refused() -> bool:
    """Whether each launched seat kind, a hand taken master seat and both quick seats are refused, and a session with no
    seat is not."""
    from hooks.context import master_coding

    with TemporaryDirectory() as home, mock.patch.dict(os.environ, {"AGENTIHOOKS_HOME": home}):
        master_coding.record_seat("taken", "probe", "master@abc123-0001")
        launched = all(_refused("launched", **{NAME: f"{kind}@abc123-0001"}) for kind in KINDS)
        return launched and _refused("taken") and _quick(home) and not _refused("outside")
