"""Live check that the installed session cron guard refuses the recurring schedule of every swarm seat, a master seat
taken by hand and both kinds of quick swarm seat included, lets the master of a quick swarm through with its Session
Root Cron alone, and leaves a session outside any swarm its own. The calls are only judged, never run."""

import os
from collections.abc import Mapping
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


def _told(session: str, call: Mapping[str, object], **environ: str) -> str | None:
    from hooks.context import session_cron_guard

    with mock.patch.dict(os.environ, {**dict.fromkeys(OWN, ""), **environ}):
        return session_cron_guard.refusal({"session_id": session, "tool_name": "CronCreate", "tool_input": call})


def _refused(session: str, advice: str = ADVICE, **environ: str) -> bool:
    return advice in str(_told(session, CALL, **environ))


def _quick(home: str) -> bool:
    """Whether a quick master, known by its pane, and a quick worker, known by its launch variables, are each told the
    seat cron of their own address, that address reaches their quick swarm, and the master alone passes with its
    Session Root Cron word for word while the worker is refused the same call."""
    from scripts.quick import paths, registry, root_cron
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
    sits = {PANE: "probe:master"}
    root: dict[str, object] = {"cron": root_cron.EXPR, "recurring": True, "prompt": root_cron.PROMPT}
    master = _refused("quick", f"--seat master@{QUICK} ", **sits) and _refused("quick", root_cron.CALL, **sits)
    named = _told("quick", root, **sits) is None and _told("quick", {**root, "cron": CALL["cron"]}, **sits) is not None
    held = _refused("quick", f"--seat eng-1@{QUICK} ", **worker) and _told("quick", root, **worker) is not None
    return reached and master and named and held


def refused() -> bool:
    """Whether each launched seat kind, a hand taken master seat and both quick seats are refused, and a session with no
    seat is not."""
    from hooks.context import master_coding

    with TemporaryDirectory() as home, mock.patch.dict(os.environ, {"AGENTIHOOKS_HOME": home}):
        master_coding.record_seat("taken", "probe", "master@abc123-0001")
        launched = all(_refused("launched", **{NAME: f"{kind}@abc123-0001"}) for kind in KINDS)
        return launched and _refused("taken") and _quick(home) and not _refused("outside")
