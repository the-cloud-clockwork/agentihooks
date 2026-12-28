"""Live check that prepare starts a landed task's worktree from dev once its branch is gone, asked of the installed code
over one task held in memory, with no repository, ledger or network read or touched."""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from scripts.swarm import naming, publish
from scripts.swarm.store import AgentRecord, SwarmError

BRANCH = "probe"
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
PULL = "https://github.com/o/r/pull/1"


def _start(link: str, held: bool) -> str:
    """The branch prepare asks the worktree script to start from, or '' for dev, while the remote holds the recorded
    branch or not."""
    here = Path("/probe")
    task: dict[str, Any] = {"id": BRANCH, "branch": BRANCH, "pr_url": link}
    asked: list[list[str]] = []

    def execute(command: list[str], *args: object, **options: object) -> str:
        asked.append(command)
        raise SwarmError("the probe cuts no worktree")

    with (
        patch.object(publish, "task_row", return_value=task),
        patch.object(publish, "named_repositories", return_value=[here]),
        patch.object(publish, "repository_task", return_value=task),
        patch.object(publish, "merged_record", return_value=False),
        patch.object(publish, "existing", return_value=None),
        patch.object(publish, "remote_head", return_value="b" * 40 if held else ""),
        patch.object(publish, "git", return_value=""),
        patch.object(publish, "execute", execute),
    ):
        try:
            publish.prepare(
                BRANCH, AgentRecord(naming.build("engineer", "a1b2c3", 1), "eng", BRANCH), str(here), MagicMock()
            )
        except SwarmError:
            pass
    command = asked[0]
    return command[command.index("--from") + 1] if "--from" in command else ""


def judged() -> bool:
    kept = f"origin/{BRANCH}"
    return (_start(COMMIT, False), _start(COMMIT, True), _start(PULL, False)) == ("", kept, kept)
