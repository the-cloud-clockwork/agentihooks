"""Live check that prepare, started by the absolute command, lets the installed worktree helper find that command outside
PATH and passes on why it built no name, played in a throwaway repository with a stand in command that fails."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import MagicMock, patch

REASON = "name: this session has no name to build on"
COMMAND = f'#!/usr/bin/env bash\n[[ "$1" == name ]] || exit 0\necho "{REASON}" >&2\nexit 3\n'


def _refused(launcher: Path, repository: Path) -> str:
    """Why prepare makes no worktree of the repository when this command started it."""
    from scripts.swarm import naming, publish
    from scripts.swarm.store import AgentRecord, SwarmError

    task: dict[str, Any] = {"id": "probe"}
    agent = AgentRecord(naming.build("engineer", "a1b2c3", 1), "eng", "probe")
    path = os.pathsep.join([str(Path(shutil.which("git") or "git").parent), os.defpath])
    with (
        patch.dict(os.environ, {"PATH": path, "WORKTREE_ROOT": str(repository.parent / "worktrees")}),
        patch.object(sys, "argv", [str(launcher)]),
        patch.multiple(
            publish,
            task_row=MagicMock(return_value=task),
            named_repositories=MagicMock(return_value=[repository]),
            repository_task=MagicMock(return_value=task),
            merged_record=MagicMock(return_value=False),
            existing=MagicMock(return_value=None),
            refusal_branch=MagicMock(return_value=""),
        ),
    ):
        try:
            publish.prepare("probe", agent, str(repository), MagicMock())
        except SwarmError as refused:
            return str(refused)
    return ""


def told() -> bool:
    """Whether the refusal holds the words of the failed command and its exit, and no usage line."""
    with TemporaryDirectory(prefix="prepare-names-failure-") as folder:
        repository, launcher = Path(folder) / "probe", Path(folder) / "bin" / "agentihooks"
        subprocess.run(["git", "init", "-q", str(repository)], check=True, capture_output=True, timeout=30)
        launcher.parent.mkdir()
        launcher.write_text(COMMAND)
        launcher.chmod(0o755)
        said = _refused(launcher, repository)
    return REASON in said and "failed (exit 3)" in said and "usage:" not in said
