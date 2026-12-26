"""The entries a login folder serves as instructions, compared by text with their source and brought up to date."""

import json
import os
import shutil
from pathlib import Path
from typing import cast

SERVED = (
    "CLAUDE.md",
    "CLAUDE.local.md",
    "settings.json",
    "keybindings.json",
    "rules",
    "commands",
    "agents",
    "hooks",
    "output-styles",
    "workflows",
    "themes",
)
SETTINGS = "settings.json"
DOCTRINE = "doctrine"
SYNCED = "synced"
CACHE = "__pycache__"
RUNTIME_SETTINGS = ("modelSettings",)


def names(folder: Path) -> set[str]:
    return {path.name for path in folder.iterdir()} - {SYNCED} if folder.is_dir() else set()


def entries(home: Path, source: Path) -> list[str]:
    """Each skill and plugin either folder holds, without the ones an account synced."""
    return [
        f"{kind}/{name}" for kind in ("skills", "plugins") for name in sorted(names(source / kind) | names(home / kind))
    ]


def _text(path: Path) -> object:
    if path.is_dir():
        return {
            str((folder / name).relative_to(path)): _text(folder / name)
            for folder, _, files in path.walk(follow_symlinks=True)
            if CACHE not in folder.parts
            for name in files
        }
    if path.is_file():
        return path.read_bytes()
    return str(path.readlink()) if path.is_symlink() else None


def _served(home: Path, name: str) -> object:
    found = _text(home / name)
    if name != SETTINGS or not isinstance(found, bytes):
        return found
    try:
        settings: object = json.loads(found)
    except ValueError:
        return found
    if not isinstance(settings, dict):
        return found
    kept = cast("dict[str, object]", settings)
    return {key: value for key, value in kept.items() if key not in RUNTIME_SETTINGS}


def stale(home: Path, source: Path) -> list[str]:
    """The entries of ``home`` whose text, read behind links, or whose name differs from the ones of ``source``."""
    return [
        name
        for name in (*SERVED, DOCTRINE, *entries(home, source))
        if (home / name).resolve() != (source / name).resolve() and _served(home, name) != _served(source, name)
    ]


def _copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir() and not source.is_symlink():
        shutil.copytree(source, target, symlinks=True)
    else:
        shutil.copy2(source, target, follow_symlinks=False)


def refresh(home: Path, source: Path, staging: Path, stale_names: list[str]) -> None:
    """Swap the named entries of ``home`` for copies of the ones of ``source``; everything else in ``home`` stays."""
    shutil.rmtree(staging, ignore_errors=True)
    for name in stale_names:
        fresh, held = staging / "fresh" / name, home / name
        wanted = os.path.lexists(source / name)
        if wanted:
            _copy(source / name, fresh)
        if os.path.lexists(held) and (not wanted or held.is_dir() or fresh.is_dir()):
            dropped = staging / "dropped" / name
            dropped.parent.mkdir(parents=True, exist_ok=True)
            held.rename(dropped)
        if wanted:
            held.parent.mkdir(exist_ok=True)
            fresh.replace(held)
    shutil.rmtree(staging, ignore_errors=True)
