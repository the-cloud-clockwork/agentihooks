"""The one list of repositories every hive holds, read from the linked bundle, and the clones a hive makes from it."""

import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from scripts.hive.repo_maintenance import recover

FILE = "repositories.json"
STAGING = ".agentihooks-cloning"
CLONES_AT_ONCE = 4
CLONE_TIMEOUT_SECONDS = 3600
FIELDS = {
    "name": re.compile(r"\.?[A-Za-z0-9][A-Za-z0-9_.-]*"),
    "url": re.compile(r"https://[^\s@/]+/[^\s@]+"),
    "branch": re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]*"),
}


@dataclass(frozen=True)
class Repository:
    name: str
    url: str
    branch: str
    gone: bool = False

    @property
    def origin(self) -> str:
        from scripts.hive.daemon import identity

        return identity(self.url)


def listed() -> list[Repository]:
    from hooks.context.profile_chain import layer_root
    from scripts.instruction_register import operator_rules

    bundle = operator_rules.linked_bundle()
    path = layer_root(bundle) / FILE if bundle else None
    if path is None or not path.is_file():
        return []
    try:
        rows: object = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        print(f"hive: {FILE} cannot be read ({type(exc).__name__})", file=sys.stderr)
        return []
    if not isinstance(rows, list):
        print(f"hive: {FILE} cannot be read (it is no list)", file=sys.stderr)
        return []
    found: list[Repository] = []
    taken: set[str] = set()
    for number, row in enumerate(cast("list[object]", rows), 1):
        repository = _parsed(row)
        if repository is None or taken & {repository.name, repository.origin}:
            needs = "a name, an https url without a login and a branch, and no name or url of a line above"
            print(f"hive: line {number} of {FILE} is left out: it needs {needs}", file=sys.stderr)
        else:
            taken |= {repository.name, repository.origin}
            found.append(repository)
    return found


def _parsed(row: object) -> Repository | None:
    if not isinstance(row, dict):
        return None
    fields = cast("dict[str, object]", row)
    values = {name: str(fields.get(name) or "") for name in FIELDS}
    if not all(pattern.fullmatch(values[name]) for name, pattern in FIELDS.items()):
        return None
    return Repository(**values, gone=fields.get("gone") is True)


def without_remote(folders: list[Path]) -> list[str]:
    """The names of the folders no other hive can hold: they have no origin, or the list says their origin is gone."""
    from scripts.hive.daemon import origin

    gone = {repository.origin for repository in listed() if repository.gone}
    return sorted(folder.name for folder in folders if _no_origin(folder) or origin(folder) in gone)


def _no_origin(path: Path) -> bool:
    from scripts.hive.daemon import ORIGIN

    git = path / ".git"
    try:
        return (git / "HEAD").is_file() and not ORIGIN.search((git / "config").read_text())
    except OSError:
        return False


def hold() -> None:
    from scripts.hive import daemon

    repositories = [repository for repository in listed() if not repository.gone]
    if not repositories:
        return
    root = daemon.checkout_root()
    paths = [Path(name) for name in reversed(daemon.repositories()) if name.startswith("/")]
    held = {daemon.origin(path): path for path in paths}
    staging = root / STAGING
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)

    def one(repository: Repository) -> None:
        try:
            if repository.origin in held:
                recover(held[repository.origin])
            else:
                _clone(repository, root / repository.name, staging)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"hive: repository {repository.name} is not held: {_reason(exc)}", file=sys.stderr)

    with ThreadPoolExecutor(CLONES_AT_ONCE) as pool:
        list(pool.map(one, repositories))
    shutil.rmtree(staging, ignore_errors=True)


def _clone(repository: Repository, target: Path, staging: Path) -> None:
    """Clone two levels below the root, where no checkout is looked for, and move the whole clone into place."""
    if target.exists():
        raise FileExistsError(f"{target} holds something else")
    with TemporaryDirectory(dir=staging) as folder:
        fresh = Path(folder) / repository.name
        subprocess.run(
            ["git", "clone", "--quiet", "--branch", repository.branch, "--", repository.url, str(fresh)],
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=CLONE_TIMEOUT_SECONDS,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        fresh.rename(target)


def _reason(exc: Exception) -> str:
    said = str(getattr(exc, "stderr", None) or "").strip()
    return said.splitlines()[-1] if said else f"{type(exc).__name__}: {exc}"
