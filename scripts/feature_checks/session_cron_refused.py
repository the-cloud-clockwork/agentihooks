"""Live check that the installed session cron guard refuses the recurring schedule of every swarm seat, a master seat
taken by hand included, and leaves a session outside any swarm its own. The calls are only judged, never run."""

import os
from tempfile import TemporaryDirectory
from unittest import mock

CALL = {"cron": "0 * * * *", "recurring": True, "prompt": "check in"}
KINDS = ("master", "slave", "engineer", "expert")
NAME = "AGENTIHOOKS_AGENT_NAME"
ADVICE = "agentihooks cron add"


def _refused(session: str, name: str = "") -> bool:
    from hooks.context import session_cron_guard

    with mock.patch.dict(os.environ, {NAME: name}):
        told = session_cron_guard.refusal({"session_id": session, "tool_name": "CronCreate", "tool_input": CALL})
    return ADVICE in str(told)


def refused() -> bool:
    """Whether each launched seat kind and a hand taken master seat are refused, and a session with no seat is not."""
    from hooks.context import master_coding

    with TemporaryDirectory() as home, mock.patch.dict(os.environ, {"AGENTIHOOKS_HOME": home}):
        master_coding.record_seat("taken", "probe", "master@abc123-0001")
        launched = all(_refused("launched", f"{kind}@abc123-0001") for kind in KINDS)
        return launched and _refused("taken") and not _refused("outside")
