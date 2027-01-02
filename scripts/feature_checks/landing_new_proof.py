"""Live check that a landing whose rebase brought in Python that touches its code is refused until GitHub holds a green
type proof of the rebased tree, over throwaway repositories and a stand in for GitHub."""

import io
import os
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager, redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

SETTINGS = {
    "user.name": "probe",
    "user.email": "probe@example.invalid",
    "commit.gpgsign": "false",
    "core.hooksPath": "/dev/null",
}
HELPER, REMOVED = "def gone() -> None: ...\n", "def other() -> None: ...\n"
CALLER = "from helper import gone\n\ngone()\n"
READER = "import helper\n\nhelper.gone()\n"


def _git(root: Path, *words: str) -> str:
    command = ["git", "-C", str(root), *words]
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=30).stdout.strip()


def _commit(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text)
    _git(root, "add", name)
    _git(root, "commit", "-q", "-m", name)


def _landings(
    folder: Path, gained: str, text: str, mine: tuple[str, str] = ("caller.py", CALLER)
) -> tuple[list[str], bool]:
    """What two landings of a file answer after dev gained this one, and whether a third lands on a green proof."""
    from scripts.swarm import landing, merge_queue, run_wait
    from scripts.swarm.store import SwarmError

    remote, dev, work = folder / "remote.git", folder / "dev", folder / "work"
    folder.mkdir()
    _git(folder, "init", "-q", "--bare", "-b", "dev", str(remote))
    _git(folder, "clone", "-q", str(remote), str(dev))
    _git(dev, "checkout", "-q", "-B", "dev")
    _commit(dev, "helper.py", HELPER)
    _git(dev, "push", "-q", "origin", "dev")
    _git(folder, "clone", "-q", "-b", "dev", str(remote), str(work))
    _git(work, "checkout", "-q", "-b", "task")
    _commit(work, *mine)
    _commit(dev, gained, text)
    _git(dev, "push", "-q", "origin", "dev")
    proven: list[str] = []

    def graphql(query: str, variables: dict[str, str], timeout: float) -> dict[str, Any]:
        jobs = {"nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}
        suites = [
            {"branch": None, "commit": {"tree": {"oid": tree}}, "checkRuns": jobs, "landingChecks": jobs}
            for tree in proven
        ]
        return {"resource": {"runs": {"nodes": [{"url": "probe", "checkSuite": suite} for suite in suites]}}}

    def refusal() -> str:
        try:
            landing.onto_dev(work, sys.executable, "probe", guard=Mock())
        except SwarmError as refused:
            return str(refused)
        return ""

    with (
        patch.object(landing.publish_queue, "github", return_value=("probe", "probe")),
        patch.object(merge_queue, "graphql", graphql),
        patch.object(run_wait, "static_findings", return_value=("", [])),
        patch.object(landing.swarm_heartbeat, "outcome"),
        patch.object(landing, "_check"),
        redirect_stderr(io.StringIO()),
    ):
        answers = [refusal(), refusal()]
        proven.append(_git(work, "rev-parse", "HEAD^{tree}"))
        return answers, refusal() == ""


@contextmanager
def _folder() -> Generator[Path]:
    settings = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": str(len(SETTINGS))}
    for index, (key, value) in enumerate(SETTINGS.items()):
        settings |= {f"GIT_CONFIG_KEY_{index}": key, f"GIT_CONFIG_VALUE_{index}": value}
    with TemporaryDirectory() as folder, patch.dict(os.environ, settings):
        yield Path(folder)


def asks() -> bool:
    """Whether a landing that calls a function dev removed is refused twice with the file and the command and lands
    once its tree is proven, while one whose rebase brought in only text lands at once."""
    with _folder() as folder:
        refused, landed = _landings(folder / "code", "helper.py", REMOVED)
        at_once, _ = _landings(folder / "text", "notes.md", "words\n")
    named = ("helper.py touches caller.py", "gh workflow run proofs.yml")
    return all(text in answer for answer in refused for text in named) and landed and at_once[0] == ""


def spares() -> bool:
    """Whether a landing goes at once when dev gained a test that reads nothing the landing changed, and is refused
    when that test reads what it changed or dev changed the lock file."""
    with _folder() as folder:
        unused, _ = _landings(folder / "unused", "test_reader.py", READER, ("helper.py", HELPER + REMOVED))
        used, _ = _landings(folder / "used", "test_reader.py", READER, ("helper.py", REMOVED))
        locked, _ = _landings(folder / "locked", "uv.lock", "version = 2\n")
    return unused[0] == "" and "test_reader.py touches helper.py" in used[0] and "uv.lock touches" in locked[0]
