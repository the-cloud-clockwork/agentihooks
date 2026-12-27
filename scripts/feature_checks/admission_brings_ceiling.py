"""Live check that the installed hub sends its session ceiling with a task it admits and the installed hive takes it over
before the launch. The claim, the task and the tool servers are stand ins, and no agent starts."""

import os
from typing import Any
from unittest.mock import Mock, patch

SLUG, HIVE = "probe", "probe-hive"
OWN, HUB = 12, 20


def taken_over() -> bool:
    from scripts import mcp_daemon, serena_router_daemon, session_bands
    from scripts.events.envelope import Envelope
    from scripts.hive.lanes import LaneTasks
    from scripts.hub.admission import Admission

    ceiling, stand_in = session_bands.HIVE_CEILING_ENV, Mock()
    hub = Admission(stand_in, stand_in, stand_in)
    claimed: dict[str, Any] = {"hive": HIVE, "name": SLUG, "task": {"id": SLUG}}
    offer = Envelope(f"ready:{SLUG}", "task.ready", SLUG, "task", SLUG, 0, 0, "readiness", {"lane": "eng"})

    def asked(_tasks: LaneTasks, _op: str, event: Envelope) -> dict[str, Any] | None:
        with patch.dict(os.environ, {ceiling: str(HUB)}):
            return hub.admit(event.swarm, {"hive": HIVE})

    with (
        patch.dict(os.environ, {ceiling: str(OWN)}),
        patch.object(Admission, "_outdated", return_value=""),
        patch.object(Admission, "_admitted", return_value=claimed),
        patch.object(LaneTasks, "_ask", asked),
        patch.object(serena_router_daemon, "ensure", return_value=True),
        patch.object(mcp_daemon, "ensure", return_value=True),
    ):
        LaneTasks(stand_in, HIVE, lambda _slug: Mock(repo_origin="")).request(offer)
        return session_bands.worker_cap(50.0, os.environ) == HUB and ceiling not in claimed
