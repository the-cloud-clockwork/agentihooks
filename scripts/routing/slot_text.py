"""The entries a login folder serves as instructions, compared by text with their source."""

import json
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
