"""Live check that the pause between two pushes passes a commit the remote branch already holds and keeps a new one
waiting, and that the stop hook's line on its push names the second the pause names."""

import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

OPENS = re.compile(r"(?:after|from) (\d\d:\d\d:\d\d) UTC")


def _git(root: Path, *words: str) -> None:
    subprocess.run(["git", "-C", str(root), *words], capture_output=True, check=True)


def _opens(text: str) -> str:
    found = OPENS.search(text)
    return found[1] if found else ""


def _refusal(root: Path) -> str:
    from hooks.context.prepush_guard import check_prepush
    from hooks.hook_manager import BlockAction

    command = f"git -C {root} push origin HEAD"
    try:
        check_prepush({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(root)})
    except BlockAction as refused:
        return str(refused)
    return ""


def passes_held_commit() -> bool:
    from scripts.gates.push_stop import told

    settings = {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "0",
        "AGENTIHOOKS_PUSH_SPACING_S": "300",
    }
    with TemporaryDirectory() as temporary, patch.dict(os.environ, settings):
        root, remote = Path(temporary, "repo"), Path(temporary, "origin.git")
        root.mkdir()
        _git(root, "init", "-q", "--bare", str(remote))
        _git(root, "init", "-q", "-b", "work")
        _git(root, "config", "user.name", "feature check")
        _git(root, "config", "user.email", "feature-check@example.invalid")
        _git(root, "config", "core.hooksPath", os.devnull)
        _git(root, "remote", "add", "origin", str(remote))
        _git(root, "commit", "-q", "--allow-empty", "-m", "pushed")
        _git(root, "push", "-q", "origin", "HEAD:work")
        held = _refusal(root)
        _git(root, "commit", "-q", "--allow-empty", "-m", "new")
        named = {_opens(_refusal(root)), _opens(_refusal(root)), _opens(told(root, "work", "a" * 40, 0))}
        return not held and len(named) == 1 and "" not in named
