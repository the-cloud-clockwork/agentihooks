"""Live check that the CI lab gives a head that changes one document no mutation part on its first look, while a head
that changes a function still searches its dependency manifest, asked of the installed expander over a made up
repository."""

import io
import subprocess
from collections.abc import Sequence
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import MagicMock

REPO = "https://github.com/probe/probe"
WAIT_S = 60.0


def _commit(repo: Path, name: str, text: str) -> str:
    """Commit one file with that text and return the commit."""
    identity = ["-c", "user.name=probe", "-c", "user.email=probe@probe", "-c", "commit.gpgsign=false"]
    (repo / name).parent.mkdir(exist_ok=True)
    (repo / name).write_text(text)
    subprocess.run(["git", "-C", str(repo), "add", name], check=True)
    subprocess.run(["git", "-C", str(repo), *identity, "commit", "-qm", name], check=True)
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def _looked(root: Path, repo: Path, base: str, head: str) -> tuple[bool, int]:
    """Return whether the head was held on its first look and how many times its manifest was searched."""
    from scripts.ci_lab import mutation_build, scheduler
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.objects import LocalObjects
    from scripts.ci_lab.units import Priority
    from scripts.ci_lab.worktrees import Mirror

    searches: list[str] = []

    def search(slug: str, _commits: Sequence[str]) -> tuple[str, bytes] | None:
        searches.append(slug)
        return None

    stored = scheduler.StoredManifests(LocalObjects(root / "objects"), search=search)
    expander: Any = scheduler.MirrorExpander(root, root, MagicMock(), stored, MagicMock())
    expander.builds = mutation_build.Builds(beside=True)
    request = GradeRequest(REPO, head, base, Priority.PULL_REQUEST, "probe", False)
    held = False
    try:
        expander._pulled_mutation(Mirror(repo, repo, REPO), request, {}, base)
    except mutation_build.Preparing:
        held = True
    expander.builds.pool.submit(bool).result(WAIT_S)
    return held, len(searches)


def at_once() -> bool:
    """Whether a head that changes one document is neither held nor searched for, while one that changes a function
    is held and its manifest searched once."""
    with TemporaryDirectory() as folder, redirect_stdout(io.StringIO()):
        root = Path(folder)
        repo = root / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        base = _commit(repo, "scripts/probe.py", "def probe():\n    return 1\n")
        document = _commit(repo, "docs/probe.md", "probe\n")
        code = _commit(repo, "scripts/probe.py", "def probe():\n    return 2\n")
        return _looked(root, repo, base, document) == (False, 0) and _looked(root, repo, base, code) == (True, 1)
