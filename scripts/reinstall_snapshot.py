"""Snapshot and restore of what a forced reinstall's clean step removes, surviving a killed process."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path

from scripts.platform_compat import file_lock

STATE_FILES = frozenset(
    {
        "state.json",
        "sync-hashes.json",
        "sync.lock",
        "sync-daemon.pid",
        "sync-daemon.heartbeat",
        ".sync-daemon.singleton.lock",
        "active-sessions.json",
        "mcp-tool-cache.json",
        "broadcast_delivery_state.json",
        "enforcement_delivery_state.json",
    }
)
STATE_DIRS = frozenset({"controls_flags", "voice_flags", "prod_bypass", "force_refresh", "state"})
STATE_GLOBS = ("ctx_refresh_*.json", "*.pid")
CLAUDE_SUBDIRS = ("rules", "skills", "agents", "commands")
CLAUDE_FILES = ("settings.json", "CLAUDE.md")
_RUNTIME_SUFFIXES = (".lock", ".pid")


def snapshot_dir(state_dir: Path) -> Path:
    """Folder holding the copies and the manifest of an unfinished forced reinstall."""
    return state_dir / "reinstall-snapshot"


def _manifest(state_dir: Path) -> Path:
    return snapshot_dir(state_dir) / "manifest.json"


def _lock(state_dir: Path) -> Path:
    return state_dir / "reinstall-snapshot.lock"


def targets(claude_home: Path, state_dir: Path) -> list[Path]:
    """Every existing path the clean step can remove, lock and pid files left out."""
    found: list[Path] = []
    for name in CLAUDE_SUBDIRS:
        sub = claude_home / name
        if sub.is_symlink():
            found.append(sub)
        elif sub.is_dir():
            found += [entry for entry in sorted(sub.iterdir()) if entry.is_symlink() or entry.is_file()]
    found += [claude_home / name for name in CLAUDE_FILES]
    found += [state_dir / name for name in sorted(STATE_FILES | STATE_DIRS)]
    for pattern in STATE_GLOBS:
        found += sorted(state_dir.glob(pattern))
    return [
        path
        for path in dict.fromkeys(found)
        if (path.exists() or path.is_symlink()) and not path.name.endswith(_RUNTIME_SUFFIXES)
    ]


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        os.symlink(os.readlink(source), destination)
    elif source.is_dir():
        shutil.copytree(source, destination, symlinks=True)
    else:
        shutil.copy2(source, destination)


def _take(state_dir: Path, paths: list[Path]) -> None:
    root = snapshot_dir(state_dir)
    _remove(root)
    (root / "items").mkdir(mode=0o700, parents=True)
    root.chmod(0o700)
    items = []
    for index, path in enumerate(paths):
        _copy(path, root / "items" / str(index))
        items.append([str(path), str(index)])
    staged = root / "manifest.tmp"
    with os.fdopen(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        json.dump({"items": items}, handle)
    os.replace(staged, _manifest(state_dir))


def _discard(state_dir: Path) -> None:
    _manifest(state_dir).unlink(missing_ok=True)
    _remove(snapshot_dir(state_dir))


def _restore(state_dir: Path) -> int:
    manifest = _manifest(state_dir)
    if not manifest.exists():
        return 0
    items = json.loads(manifest.read_text())["items"]
    for original, name in items:
        target = Path(original)
        _remove(target)
        _copy(snapshot_dir(state_dir) / "items" / name, target)
    _discard(state_dir)
    return len(items)


def run(state_dir: Path, work: Callable[[], None], claude_home: Path | None = None) -> int:
    """Run *work* under the reinstall lock; with *claude_home*, put the removed install back if it does not finish.

    Any snapshot a killed reinstall left is restored first. Returns how many paths that restored.
    """
    with file_lock(_lock(state_dir)):
        restored = _restore(state_dir)
        if claude_home is None:
            work()
            return restored
        _take(state_dir, targets(claude_home, state_dir))
        try:
            work()
        except BaseException:
            _restore(state_dir)
            raise
        _discard(state_dir)
        return restored


def recover(state_dir: Path) -> int:
    """Restore a snapshot whose reinstall died; a held lock means it is still running and is left alone."""
    if not _manifest(state_dir).exists():
        return 0
    try:
        with file_lock(_lock(state_dir), blocking=False):
            return _restore(state_dir)
    except OSError:
        return 0
