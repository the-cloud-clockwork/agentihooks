"""Live check that prepare starts a continued task's worktree from dev once dev holds its branch's work under other
hashes, and from the branch while it holds other work, over a throwaway repository: no ledger is read and no worktree is
cut."""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from scripts.feature_checks import landed_branch_leaves
from scripts.swarm import naming, publish
from scripts.swarm.store import AgentRecord, SwarmError


def _start(work: Path, branch: str, *, source: str = "") -> str:
    """The start point prepare asks the worktree script for, or '' for dev."""
    task: dict[str, Any] = {"id": "probe"}
    if source:
        task[source] = {"continue_from": f"origin/{branch}"}
    else:
        task["branch"] = branch
    asked: list[list[str]] = []
    native = publish.execute

    def execute(command: list[str], *args: Any, **options: Any) -> str:
        if command[0] != "bash":
            return native(command, *args, **options)
        asked.append(command)
        raise SwarmError("the probe cuts no worktree")

    agent = AgentRecord(naming.build("engineer", "a1b2c3", 1), "eng", "probe")
    with patch.object(publish, "task_row", return_value=task), patch.object(publish, "execute", execute):
        try:
            publish.prepare("probe", agent, str(work), MagicMock())
        except SwarmError:
            pass
    command = asked[0]
    return command[command.index("--from") + 1] if "--from" in command else ""


def judged() -> bool:
    with landed_branch_leaves.published() as (_, work):
        return (_start(work, "landed"), _start(work, "open")) == ("", "origin/open")
