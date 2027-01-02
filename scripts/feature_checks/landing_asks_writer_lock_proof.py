import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from scripts.swarm import naming
from scripts.swarm.store import SwarmError


def _git(root: Path, *words: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=check",
            "-c",
            "user.email=check@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *words,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()


def _commit(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text)
    _git(root, "add", path)
    _git(root, "commit", "-qm", "write input")


def _land(root: Path, slug: str) -> str:
    from scripts.swarm import landing

    try:
        landing.onto_dev(root, sys.executable, slug, guard=Mock())
    except SwarmError as error:
        return str(error)
    return ""


def _scenario(folder: Path) -> bool:
    from scripts.swarm import landing, merge_queue

    remote, root = folder / "remote.git", folder / "work"
    _git(folder, "init", "-q", "--bare", "-b", "dev", str(remote))
    _git(folder, "clone", "-q", str(remote), str(root))
    _commit(root, ".github/input-keys.json", json.dumps({"writer-lock": {"paths": ["scripts"]}}))
    _commit(root, "scripts/input.txt", "base\n")
    _git(root, "push", "-q", "origin", "HEAD:dev")
    session = {**os.environ, "CLAUDE_CODE_SESSION_ID": str(uuid4())}
    branch, slug = naming.worktree(session), naming.small_slug(session)
    _git(root, "checkout", "-qb", branch)
    with (
        patch.object(landing, "_asked", return_value=None),
        patch.object(landing, "_check"),
        patch.object(landing.publish_queue, "github", return_value=("team", "repo")),
        patch.object(landing.swarm_heartbeat, "outcome"),
        patch.object(merge_queue, "rest", return_value={"workflow_runs": []}) as reader,
        redirect_stderr(io.StringIO()),
    ):
        _commit(root, "notes.md", "other input\n")
        if _land(root, slug) or reader.called:
            return False
        _commit(root, "scripts/input.txt", "changed\n")
        refused = _land(root, slug)
        if f"gh workflow run writer-lock.yml --ref {branch}" not in refused:
            return False
        reader.return_value = {
            "workflow_runs": [
                {
                    "head_sha": _git(root, "rev-parse", "HEAD"),
                    "head_branch": branch,
                    "event": "workflow_dispatch",
                    "status": "completed",
                    "conclusion": "success",
                    "html_url": "https://github.com/team/repo/actions/runs/19",
                }
            ],
        }
        return not _land(root, slug) and _git(remote, "rev-parse", "dev") == _git(root, "rev-parse", "HEAD")


def asks() -> bool:
    with TemporaryDirectory() as folder:
        return _scenario(Path(folder))
