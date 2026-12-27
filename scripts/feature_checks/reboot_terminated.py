"""Live check that the first tick after a restart leaves an agent terminated on purpose ended and resumes one the restart
cut off once, asked of the installed code over a stand in store."""

from contextlib import AbstractContextManager, ExitStack, nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from scripts.swarm import naming

SLUG, BOOT = "probe", "new boot"
CUT_OFF, TERMINATED = (naming.build("engineer", "a1b2c3", number) for number in (1, 2))


def _resumed() -> list[str]:
    """The agents two ticks of one new boot reopen, of one the restart cut off and one with a terminate marker."""
    from scripts.hive import reports
    from scripts.swarm import commands, dead_resume, deliberate_exit, master_lock, reboot, resume
    from scripts.swarm.store import AgentRecord

    agents = [AgentRecord(name, "eng", name, state="working") for name in (CUT_OFF, TERMINATED)]
    boots, reopened = ["old boot"], list[str]()

    def seen(_key: str) -> str:
        return boots[-1]

    def handled(_key: str, boot: str) -> None:
        boots.append(boot)

    def held(*_given: Any) -> AbstractContextManager[str]:
        return nullcontext("")

    def in_order(_store: Any, lost: list[AgentRecord]) -> list[AgentRecord]:
        return lost

    store, runtime = MagicMock(), MagicMock()
    store.agents.return_value = agents
    store.handoff.return_value = ""
    store.config.return_value = SimpleNamespace(state="running")
    store.redis.get.side_effect = seen
    store.redis.set.side_effect = handled
    runtime.live_names.return_value = set[str]()

    def marked(_store: Any, _slug: str, name: str) -> bool:
        return name == TERMINATED

    def reopen(*given: Any, **_named: Any) -> bool:
        reopened.append(given[4].name)
        return True

    with ExitStack() as patched:
        for swapped in (
            patch.object(master_lock, "held", held),
            patch.object(commands, "hive_id", return_value="probe-hive"),
            patch.object(reports, "host", return_value=""),
            patch.object(reboot, "recorded", return_value={CUT_OFF, TERMINATED}),
            patch.object(reboot, "start_server", return_value=[]),
            patch.object(resume, "occupants_first", in_order),
            patch.object(deliberate_exit, "recorded", marked),
            patch.object(dead_resume, "_reason", return_value=""),
            patch.object(dead_resume, "reopen", reopen),
        ):
            patched.enter_context(swapped)
        for _ in range(2):
            reboot.boot_pass(SLUG, store, None, runtime, 1, current=BOOT)
    return reopened


def stays_ended() -> bool:
    """Whether a restart brings back the agent it cut off, once, and never the one terminated on purpose."""
    return _resumed() == [CUT_OFF]
