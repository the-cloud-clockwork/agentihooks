"""Removes the claude ai login folders of ended sessions once their conversations are in the shared folder."""

import json
import os
import shutil
from pathlib import Path

from hooks.lifecycle.codex_homes import references
from hooks.lifecycle.liveness import Snapshot
from hooks.lifecycle.scratch import walk_stats
from scripts import master_claude_login as login
from scripts.claude_config import ROUTE_FOLDER, claude_home
from scripts.profiles.homes import live_homes
from scripts.routing import slot_links

SETTLE_S = 600
LOG = "gc-login-folders.jsonl"
KEPT = {*slot_links.SHARED, slot_links.PLANS}
SHORTER = "{path} is longer than the newer {kept}"


def _folders(path: Path) -> list[Path]:
    return [entry for entry in sorted(path.iterdir()) if entry.is_dir() and not entry.is_symlink()]


def _keep(source: str, destination: str) -> None:
    found, kept = Path(source), Path(destination)
    if kept.exists():
        older, newer = sorted((found, kept), key=lambda path: (path.stat().st_mtime, path == kept))
        if found.suffix == ".jsonl" and newer.stat().st_size < older.stat().st_size:
            raise OSError(SHORTER.format(path=older, kept=newer))
        if newer == kept:
            return
    shutil.copy2(source, destination)


def _links(folder: str, names: list[str]) -> list[str]:
    return [name for name in names if (Path(folder) / name).is_symlink()]


def _share(directory: Path, shared: Path) -> None:
    """Bring the conversations into ``shared``, and from a linked folder also the files its session made in it; an older
    copy only holds the main folder's own files again."""
    for name in sorted(KEPT):
        held = directory / name
        if held.is_dir() and not held.is_symlink():
            shutil.copytree(held, shared / name, ignore=_links, dirs_exist_ok=True, copy_function=_keep)
    if (directory / "CLAUDE.md").is_symlink():
        for made in list(directory.iterdir()):
            if not (made.is_symlink() or slot_links._own(made.name) or os.path.lexists(shared / made.name)):  # pyright: ignore[reportPrivateUsage]
                shutil.move(made, shared / made.name)


def _live(directory: Path, proc: Path) -> bool:
    return any(path.is_relative_to(directory.resolve()) for path in live_homes(proc))


def _remove(directory: Path, shared: Path, proc: Path, now: float) -> bool:
    """Remove the folder unless a launch took it since; the agent's folder stays with its lock, which a launch may be
    waiting on."""
    with login._locked(directory.parent):  # pyright: ignore[reportPrivateUsage]
        if _live(directory, proc) or now - walk_stats(directory)[0] < SETTLE_S:
            return False
        _share(directory, shared)
        shutil.rmtree(directory)
    return True


def sweep_login_folders(
    snap: Snapshot,
    home: Path,
    scope: str = "",
    act: bool = False,
    proc: Path = Path("/proc"),
    main: Path | None = None,
) -> list[dict[str, object]]:
    root = home / ROUTE_FOLDER
    if root.is_symlink() or not root.is_dir():
        return []
    shared = main or claude_home({name: value for name, value in os.environ.items() if name != "CLAUDE_CONFIG_DIR"})
    refs = references(snap, proc)
    records: list[dict[str, object]] = []
    for directory in [entry for folder in _folders(root) for entry in _folders(folder)]:
        if scope and not directory.is_relative_to(scope):
            continue
        if _live(directory, proc) or any(f"{directory}/" in ref for ref in refs):
            continue
        newest, size = walk_stats(directory)
        if snap.now - newest < SETTLE_S:
            continue
        info: dict[str, object] = {"path": str(directory), "bytes": size, "action": "would remove"}
        if act:
            try:
                if not _remove(directory, shared, proc, snap.now):
                    continue
                info["action"] = "removed"
                with (home / LOG).open("a") as log:
                    log.write(json.dumps(info) + "\n")
            except OSError as exc:
                info = {"path": str(directory), "action": "error", "error": str(exc)}
        records.append(info)
    return records
