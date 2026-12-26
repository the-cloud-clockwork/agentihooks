"""Live check that the installed dev log asks git a handful of times, whatever the number of commits, notes and releases,
asked of a made up repository."""

import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

COMMITS = 300
HANDFUL = 10
SECONDS = 30


def _git(repo: Path, *args: str, given: str = "") -> str:
    command = ["git", "-C", str(repo), *args]
    done = subprocess.run(command, check=True, capture_output=True, text=True, input=given, timeout=SECONDS)
    return done.stdout


def _commit(ref: str, message: str, change: str) -> str:
    head = f"commit {ref}\ncommitter check <check@localhost> {int(time.time())} +0000\n"
    return f"{head}data {len(message)}\n{message}\n{change}\n"


def _history(repo: Path) -> None:
    """Fill the repository with commits that each add a note and with one release of each commit."""
    _git(repo, "init", "-q")
    noted: list[str] = []
    for number in range(COMMITS):
        note = f"- Note {number}."
        change = f"M 100644 inline changelog.d/{number}.md\ndata {len(note)}\n{note}\n"
        noted.append(_commit("refs/heads/dev", f"Change {number}", change))
    _git(repo, "fast-import", "--quiet", given="".join(noted))
    shas = _git(repo, "rev-list", "refs/heads/dev").split()
    released = [
        _commit(f"refs/tags/v1.0.{number}", f"Graded dev revision: {sha}", f"from {sha}\n")
        for number, sha in enumerate(shas)
    ]
    _git(repo, "fast-import", "--quiet", given="".join(released))


def few() -> bool:
    """Whether every commit but the first, which never shows a note, shows its note and release after a few git calls."""
    from scripts import dev_changelog

    calls: list[object] = []

    def counted(command: list[str], **options: Any) -> Any:
        calls.append(command)
        return subprocess.run(command, **options)

    with TemporaryDirectory() as folder:
        repo = Path(folder)
        _history(repo)
        with patch.object(dev_changelog, "subprocess", SimpleNamespace(run=counted)):
            entries = dev_changelog.build_entries(repo, "refs/heads/dev")
    shown = [entry for entry in entries if entry.fragment and entry.release]
    return len(shown) == COMMITS - 1 and len(calls) <= HANDFUL
