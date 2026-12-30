import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch


def returned() -> bool:
    from hooks import hook_manager
    from scripts.gates.base import Call, Who
    from scripts.gates.subagents import SubagentBudget
    from scripts.gates.verdicts import Verdicts
    from scripts.swarm import naming

    who = Who(name=naming.build("engineer", "a1b2c3", 1), swarm="probe-swarm", lane="eng", task="probe-task")
    row: dict[str, Any] = {"id": who.task}

    def update(
        slug: str, task: str, fields: dict[str, Any], *, by: str, if_match: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if all(
            row.get(key, {} if key == "review_reader_launches" else []) == value
            for key, value in (if_match or {}).items()
        ):
            row.update(fields)
        return dict(row)

    def task(slug: str, task_id: str) -> dict[str, Any]:
        return dict(row)

    ledger = SimpleNamespace(task=task, update_task=update)

    def after(tool_use_id: str, reader: str, refused: bool) -> list[str]:
        launch = {"tool_name": "Agent", "tool_input": {"name": reader}, "tool_use_id": tool_use_id}
        SubagentBudget().decide(Call.from_payload(launch), who, Verdicts(who.swarm, SubagentBudget.name))
        if refused:
            hook_manager._denied_tool_end(launch)  # pyright: ignore[reportPrivateUsage]
        return list(row.get("review_readers", []))

    with (
        TemporaryDirectory() as folder,
        patch("scripts.gates.log.swarm_home", lambda: Path(folder)),
        patch.dict(
            os.environ,
            {
                "AGENTIHOOKS_SWARM": who.swarm,
                "AGENTIHOOKS_SWARM_TASK": who.task,
                "AGENTIHOOKS_SWARM_LANE": who.lane,
                "AGENTIHOOKS_AGENT_NAME": who.name,
            },
        ),
        patch("scripts.swarm.ledger_client.LedgerClient", return_value=ledger),
        patch.object(hook_manager, "_swarm_tool_end"),
    ):
        return [
            after("first", "spec-reader", True),
            after("second", "spec-reader", False),
            after("third", "spec-reader", True),
            after("fourth", "standards-reader", True),
        ] == [[], ["spec-reader"], ["spec-reader"], ["spec-reader"]]
