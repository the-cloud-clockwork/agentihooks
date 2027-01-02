"""Live check that the pause between two pushes passes a commit the remote branch already holds and keeps a new one
waiting, with a refusal leaving the allowed second where it was."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

PUSHED = 1_000


def _git(root: Path, *words: str) -> None:
    subprocess.run(["git", "-C", str(root), *words], capture_output=True, check=True)


def _refusal(root: Path, now: int) -> str:
    from hooks.context import prepush_guard

    return prepush_guard._crowded([(root, ["origin", "HEAD"])], now, settled=True) or ""


def passes_held_commit() -> bool:
    settings = {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "0",
        "GIT_COMMITTER_DATE": f"@{PUSHED} +0000",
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
        held = _refusal(root, PUSHED + 10)
        _git(root, "commit", "-q", "--allow-empty", "-m", "new")
        refusals = [_refusal(root, PUSHED + seconds) for seconds in (10, 60)]
        return not held and all("after 00:21:40 UTC" in refusal for refusal in refusals)
