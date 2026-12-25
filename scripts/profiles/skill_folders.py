"""Skills kept as real folders: copied whole and known by a digest of their files, links and execute bits."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

CACHE = "__pycache__"
SKILL_FILE = "SKILL.md"


def _entry(path: Path) -> str | None:
    if path.is_symlink():
        return f"link:{path.readlink()}"
    if path.is_file():
        return f"{path.stat().st_mode & 0o111}:{hashlib.sha256(path.read_bytes()).hexdigest()}"
    return None


def digest(folder: Path) -> str:
    """One digest of all the folder holds but Python's cache, or "" when no real folder is there."""
    if folder.is_symlink() or not folder.is_dir():
        return ""
    found = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        name = path.relative_to(folder)
        if CACHE not in name.parts and (entry := _entry(path)) is not None:
            found.update(f"{name}\0{entry}\0".encode())
    return found.hexdigest()


def copy(source: Path, folder: Path, listed: bool = True) -> None:
    """Copy a skill whole, its inner links kept; one that is not listed goes without the file harnesses list it by."""

    def skipped(directory: str, names: list[str]) -> set[str]:
        hidden = {CACHE} if listed or Path(directory) != source else {CACHE, SKILL_FILE}
        return hidden.intersection(names)

    shutil.copytree(source, folder, symlinks=True, ignore=skipped)
