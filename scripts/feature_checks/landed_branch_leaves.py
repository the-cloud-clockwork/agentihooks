"""Live check that a published branch counts as landed once dev holds its patches under other hashes, and not before,
over a throwaway repository: nothing asks GitHub and nothing is removed."""

import os
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SETTINGS = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "probe",
    "GIT_AUTHOR_EMAIL": "probe@example.invalid",
    "GIT_COMMITTER_NAME": "probe",
    "GIT_COMMITTER_EMAIL": "probe@example.invalid",
}


def _git(root: Path, *words: str) -> str:
    command = ["git", "-C", str(root), "-c", "core.hooksPath=/dev/null", *words]
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=30).stdout.strip()


def _commit(root: Path, name: str) -> None:
    (root / name).write_text(f"{name}\n")
    _git(root, "add", name)
    _git(root, "commit", "-q", "-m", name)


@contextmanager
def published() -> Generator[tuple[Path, Path], None, None]:
    """Yield a throwaway remote and its clone on dev: dev holds the work of the branch landed under another hash and
    not the work of the branch open."""
    with TemporaryDirectory() as folder, patch.dict(os.environ, SETTINGS):
        remote, work = Path(folder) / "remote.git", Path(folder) / "work"
        _git(Path(folder), "init", "-q", "--bare", "-b", "dev", str(remote))
        _git(Path(folder), "clone", "-q", str(remote), str(work))
        _git(work, "checkout", "-q", "-B", "dev")
        _commit(work, "base")
        for name in ("landed", "open"):
            _git(work, "checkout", "-q", "-b", name, "dev")
            _commit(work, name)
        _git(work, "checkout", "-q", "dev")
        _commit(work, "moved")
        _git(work, "cherry-pick", "landed")
        _git(work, "push", "-q", "origin", "dev", "landed", "open")
        yield remote, work


def leaves() -> bool:
    """Whether a branch whose work dev holds under another hash is named landed and one with other work is kept."""
    from hooks.lifecycle import landed

    pulls: set[str] = set()
    with published() as (remote, work):
        with patch.object(landed, "_open_pulls", return_value=pulls):
            said = landed.drop(work, ["landed", "open"], act=False)
        listed = _git(remote, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads").split()
    kept = said["open"] == "kept: it holds work that is not on dev"
    return said["landed"] == landed.LANDED and kept and listed == ["dev", "landed", "open"]
