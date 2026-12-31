"""Live check that the installed hooks tell the master of a quick swarm, and nobody else, to set its Session Root Cron
while the file of session crons holds none, at its start and at its stop, and tell it nothing once the file holds it.
The cron is recorded as the hook records it and never created."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

PANE = "HERDR_PANE_ID"
OWN = ("AGENTIHOOKS_AGENT_NAME", PANE, "AGENTIHOOKS_QUICK_SEAT", "AGENTIHOOKS_QUICK_DIR", "AGENTIHOOKS_TARGET")
QUICK = "quick-abc12345"
JOB = "probe"


def _told(stop: bool = False, **environ: str) -> str:
    from hooks.context import quick_root_cron

    with mock.patch.dict(os.environ, {**dict.fromkeys(OWN, ""), **environ}):
        return quick_root_cron.stop({}) if stop else quick_root_cron.missing({})


def _set(**environ: str) -> bool:
    from hooks.context import session_crons
    from scripts.quick import root_cron

    call = {"cron": root_cron.EXPR, "recurring": True, "prompt": root_cron.PROMPT}
    with mock.patch.dict(os.environ, {**dict.fromkeys(OWN, ""), **environ}):
        return session_crons.record({"tool_name": "CronCreate", "tool_input": call, "tool_response": {"id": JOB}})


def told() -> bool:
    """Whether a quick master with no Session Root Cron is told its exact call at start and at stop, a quick worker and
    a session outside any quick swarm are told nothing, and the master hears nothing once the cron is recorded."""
    from scripts.quick import paths, registry, root_cron

    with TemporaryDirectory() as home, mock.patch.dict(os.environ, {"AGENTIHOOKS_HOME": home}):
        folder = Path(home) / QUICK
        seats = tuple(
            registry.Seat(place, seat, f"probe:{seat}", "claude", f"{QUICK}-{seat}")
            for place, seat in enumerate(("master", "eng-1"), 1)
        )
        registry.save(folder, registry.Swarm(QUICK, home, seats))
        paths.register(os.environ, QUICK, folder)
        master, worker = {PANE: "probe:master"}, {PANE: "probe:eng-1"}
        asked = root_cron.CALL in _told(**master) and root_cron.CALL in _told(stop=True, **master)
        others = not (_told(**worker) or _told(stop=True, **worker) or _told() or _told(stop=True))
        return asked and others and _set(**master) and not (_told(**master) or _told(stop=True, **master))


if __name__ == "__main__":
    raise SystemExit(0 if told() else 1)
