"""The config folder of a claude ai slot: its own login files, and a link to every entry of the folder it reads."""

import json
import os
import shutil
import time
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from scripts import master_claude_login as login
from scripts.profiles import binding

OWN = (login.CREDENTIALS, login.CONFIG, binding.FILE, "backups")
SHARED = (
    "projects",
    "sessions",
    "session-env",
    "file-history",
    "shell-snapshots",
    "tasks",
    "todos",
    "plans",
    "paste-cache",
    "uploads",
)


def _read(path: Path) -> dict[str, object]:
    try:
        found = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return cast("dict[str, object]", found) if isinstance(found, dict) else {}


def _links(folder: str, names: list[str]) -> list[str]:
    return [name for name in names if (Path(folder) / name).is_symlink()]


def _copy_newer(source: str, destination: str) -> None:
    found = Path(destination)
    if not found.exists() or Path(source).stat().st_mtime > found.stat().st_mtime:
        shutil.copy2(source, destination)


def _private(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(login.PRIVATE_FILE)


def build(folder: Path, source: Path, account_file: Mapping[str, object]) -> Path:
    """Link ``folder / "claude"`` to ``source`` and return it. A folder an older version copied is set aside whole
    once its session files are in ``source``."""
    target, staging = folder / "claude", folder / "staging"
    linked = binding.SOURCE in _read(target / binding.FILE)
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(mode=login.PRIVATE_DIR)
    for name in SHARED:
        shared, held = (source / name).resolve(), target / name
        shared.mkdir(parents=True, exist_ok=True)
        (staging / name).symlink_to(shared)
        if held.is_dir() and not held.is_symlink():
            shutil.copytree(held, shared, ignore=_links, dirs_exist_ok=True, copy_function=_copy_newer)
    for made in target.iterdir() if linked else ():
        if not made.is_symlink() and made.name not in OWN and not os.path.lexists(source / made.name):
            shutil.move(made, source / made.name)
    for entry in source.iterdir():
        if entry.name not in (*OWN, *SHARED):
            (staging / entry.name).symlink_to(entry.absolute())
    grant = target / login.CREDENTIALS
    if grant.is_file() and not grant.is_symlink():
        _private(staging / login.CREDENTIALS, grant.read_text())
    _private(staging / login.CONFIG, json.dumps(dict(account_file)))
    evidence = {**_read(source / binding.FILE), "home": str(target.resolve()), binding.SOURCE: str(source)}
    (staging / binding.FILE).write_text(json.dumps(evidence) + "\n")
    for name in login.MANIFESTS:
        if (source.parent / name).is_file():
            shutil.copyfile(source.parent / name, folder / name)
    aside = folder / f"copy-{time.time_ns()}"
    if target.exists():
        target.rename(aside)
    staging.rename(target)
    if linked:
        shutil.rmtree(aside)
    return target
