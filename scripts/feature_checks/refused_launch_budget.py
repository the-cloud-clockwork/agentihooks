"""Live check that the installed hooks give back the sub agent budget of a launch another guard refused and keep the
count of an admitted one, asked of the installed code over a gate folder of its own."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SWARM, TASK = "probe-swarm", "probe-task"


def given_back() -> bool:
    """Whether a refused launch leaves the task's launch count as it was, before and after an admitted one."""
    from hooks import hook_manager
    from scripts.gates.base import Call, Who
    from scripts.gates.budget import Budget
    from scripts.gates.subagents import SubagentBudget
    from scripts.gates.verdicts import Verdicts
    from scripts.swarm import naming

    who = Who(name=naming.build("engineer", "a1b2c3", 1), swarm=SWARM, lane="eng", task=TASK)

    def count_after(tool_use_id: str, refused: bool) -> int:
        launch = {"tool_name": "Agent", "tool_input": {"subagent_type": "probe"}, "tool_use_id": tool_use_id}
        SubagentBudget().decide(Call.from_payload(launch), who, Verdicts(SWARM, SubagentBudget.name))
        if refused:
            hook_manager._denied_tool_end(launch)  # pyright: ignore[reportPrivateUsage]
        return Budget(SWARM, SubagentBudget.name).spent(TASK, "launches")  # pyright: ignore[reportUnknownMemberType]

    with (
        TemporaryDirectory() as folder,
        patch("scripts.gates.log.swarm_home", lambda: Path(folder)),
        patch.dict(os.environ, {"AGENTIHOOKS_SWARM": SWARM}),
        patch.object(hook_manager, "_swarm_tool_end"),
    ):
        return [count_after("first", True), count_after("second", False), count_after("third", True)] == [0, 1, 1]
