"""Snapshot and restore of what a forced reinstall's clean step removes, surviving a killed process."""

from __future__ import annotations

import contextlib
import filecmp
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from pathlib import Path

from scripts import owned_launches
from scripts.platform_compat import fcntl, reentrant_file_lock

STATE_FILES = frozenset(
    {
        "state.json",
        "sync-hashes.json",
        "sync-daemon.pid",
        "sync-daemon.heartbeat",
        ".sync-daemon.singleton.lock",
        "active-sessions.json",
        "mcp-tool-cache.json",
        "broadcast.json",
        "broadcast_delivery_state.json",
        "broadcast_delivery_ended.json",
    }
)
STATE_DIRS = frozenset({"controls_flags", "voice_flags", "prod_bypass", "force_refresh", "state"})
STATE_GLOBS = ("ctx_refresh_*.json", "*.pid")
CLAUDE_SUBDIRS = ("rules", "skills", "agents", "commands")
CLAUDE_FILES = ("settings.json", "CLAUDE.md")
LOCK_WAIT_S = 300
_RUNTIME_SUFFIXES = (".lock", ".pid")


class LockBusy(TimeoutError):
    """Another reinstall held the lock past the wait."""


def snapshot_dir(state_dir: Path) -> Path:
    """Folder holding the copies and the manifest of an unfinished forced reinstall."""
    return state_dir / "reinstall-snapshot"


def displaced_dir(state_dir: Path) -> Path:
    """Folder keeping what a restore found in place of the old install."""
    return state_dir / "reinstall-displaced"


def _manifest(state_dir: Path) -> Path:
    return snapshot_dir(state_dir) / "manifest.json"


def _lock(state_dir: Path) -> Path:
    return state_dir / "reinstall-snapshot.lock"


def _skill_copies(claude_home: Path, state_dir: Path) -> list[Path]:
    from scripts.profiles import skills_cache

    try:
        state = json.loads((state_dir / "state.json").read_text())
    except (OSError, ValueError):
        return []
    return [path for path in sorted(skills_cache.recorded(state)) if path.parent == claude_home / skills_cache.KIND]


def targets(claude_home: Path, state_dir: Path) -> list[Path]:
    """Every existing path the clean step can remove, lock and pid files left out."""
    found: list[Path] = []
    for name in CLAUDE_SUBDIRS:
        sub = claude_home / name
        if sub.is_symlink():
            found.append(sub)
        elif sub.is_dir():
            found += [entry for entry in sorted(sub.iterdir()) if entry.is_symlink() or entry.is_file()]
    found += _skill_copies(claude_home, state_dir)
    found += [claude_home / name for name in CLAUDE_FILES]
    found += [state_dir / name for name in sorted(STATE_FILES | STATE_DIRS)]
    for pattern in STATE_GLOBS:
        found += sorted(state_dir.glob(pattern))
    return [path for path in dict.fromkeys(found) if _present(path) and not path.name.endswith(_RUNTIME_SUFFIXES)]


def _present(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif _present(path):
        path.unlink()


def _copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        os.symlink(os.readlink(source), destination)
    elif source.is_dir():
        shutil.copytree(source, destination, symlinks=True, copy_function=_copy_file)
    else:
        shutil.copy2(source, destination)


def _copy_file(source: str, destination: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        shutil.copy2(source, destination)


def _running_daemon() -> dict[str, str] | None:
    from scripts import mcp_daemon

    status = mcp_daemon.status()
    if not status.running:
        return None
    argv = mcp_daemon.read_pidfile().get("argv") or [sys.executable]
    return {
        "transport": status.live_transport or status.configured_transport,
        "python": str(argv[0]),
        "cwd": str(Path(mcp_daemon.__file__).resolve().parents[1]),
    }


def start_daemon(state_dir: Path, daemon: dict[str, str]) -> None:
    """Start the MCP daemon the clean step stopped; a failure is logged, never raised."""
    try:
        from scripts import mcp_daemon

        state = mcp_daemon.ensure_running(daemon["transport"], daemon["python"], daemon["cwd"], restart=False)
        _log(state_dir, {"daemon": state.detail, "running": state.running})
    except Exception as exc:
        _log(state_dir, {"daemon_start_failed": str(exc)})


def _start_daemon(state_dir: Path, daemon: dict[str, str] | None) -> None:
    if not daemon:
        return
    code = "import json, sys; from pathlib import Path; from scripts import reinstall_snapshot as s; "
    code += "s.start_daemon(Path(sys.argv[1]), json.loads(sys.argv[2]))"
    try:
        owned_launches.job(
            lambda: subprocess.Popen(
                [sys.executable, "-c", code, str(state_dir), json.dumps(daemon)],
                cwd=daemon["cwd"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        )
    except Exception as exc:
        _log(state_dir, {"daemon_start_failed": str(exc)})


def _take(state_dir: Path, paths: list[Path]) -> None:
    root = snapshot_dir(state_dir)
    _remove(root)
    (root / "items").mkdir(mode=0o700, parents=True)
    root.chmod(0o700)
    items: list[list[str]] = []
    for index, path in enumerate(paths):
        try:
            _copy(path, root / "items" / str(index))
        except FileNotFoundError:
            continue
        items.append([str(path), str(index)])
    staged = root / "manifest.tmp"
    with os.fdopen(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        json.dump({"items": items, "daemon": _running_daemon()}, handle)
    os.replace(staged, _manifest(state_dir))


def discard(state_dir: Path) -> None:
    """End the snapshot: the install it guards finished, so nothing after this rolls it back."""
    _manifest(state_dir).unlink(missing_ok=True)
    _remove(snapshot_dir(state_dir))


def _log(state_dir: Path, record: dict[str, object]) -> None:
    log = state_dir / "logs" / "reinstall-restore.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as handle:
        handle.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **record}) + "\n")


def _items(state_dir: Path) -> tuple[list[tuple[Path, Path]], dict[str, str] | None] | None:
    root = snapshot_dir(state_dir)
    try:
        record = json.loads(_manifest(state_dir).read_text())
        items = [(Path(original), root / "items" / name) for original, name in record["items"]]
        daemon = record.get("daemon")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not all(_present(source) for _, source in items):
        return None
    return items, daemon


def _same(target: Path, source: Path) -> bool:
    if target.is_symlink() or source.is_symlink():
        return target.is_symlink() and source.is_symlink() and os.readlink(target) == os.readlink(source)
    if target.is_dir() and source.is_dir():
        names = sorted(entry.name for entry in target.iterdir())
        return names == sorted(entry.name for entry in source.iterdir()) and all(
            _same(target / name, source / name) for name in names
        )
    return target.is_file() and source.is_file() and filecmp.cmp(target, source, shallow=False)


def _put_back(target: Path, source: Path, displaced: Path) -> str | None:
    if _same(target, source):
        return None
    staged = target.with_name(f".{target.name}.reinstall-restore")
    _remove(staged)
    _copy(source, staged)
    moved = None
    if _present(target):
        displaced.mkdir(mode=0o700, parents=True, exist_ok=True)
        moved = str(displaced / f"{len(list(displaced.iterdir()))}-{target.name}")
        shutil.move(target, moved)
    os.replace(staged, target)
    return moved


def _restore(state_dir: Path) -> int:
    if not _manifest(state_dir).exists():
        return 0
    found = _items(state_dir)
    if found is None:
        _manifest(state_dir).replace(snapshot_dir(state_dir) / "manifest.broken")
        _log(state_dir, {"broken": str(snapshot_dir(state_dir))})
        return 0
    items, daemon = found
    displaced_dir(state_dir).mkdir(mode=0o700, exist_ok=True)
    displaced = displaced_dir(state_dir) / f"{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}"
    try:
        moved = {str(target): _put_back(target, source, displaced) for target, source in items}
    except Exception as exc:
        _manifest(state_dir).replace(snapshot_dir(state_dir) / "manifest.failed")
        _log(state_dir, {"failed": str(snapshot_dir(state_dir)), "error": str(exc)})
        raise
    discard(state_dir)
    _log(state_dir, {"restored": len(items), "displaced": {k: v for k, v in moved.items() if v}})
    _start_daemon(state_dir, daemon)
    return len(items)


@contextlib.contextmanager
def _held(state_dir: Path, wait_s: float) -> Generator[None]:
    if fcntl is None:
        yield
        return
    path = _lock(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    handle.seek(0)
                    holder = handle.read().strip() or "an unknown process"
                    raise LockBusy(f"another agentihooks reinstall holds {path}: {holder}") from None
                time.sleep(0.5)
        handle.truncate(0)
        handle.write(f"pid {os.getpid()}: {' '.join(sys.argv)}\n")
        handle.flush()
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _install_lock(state_dir: Path, *, blocking: bool = True) -> contextlib.AbstractContextManager[None]:
    return reentrant_file_lock(state_dir / "sync.lock", blocking=blocking)


def _restore_leftover(state_dir: Path, *, blocking: bool) -> int:
    if not _manifest(state_dir).exists():
        return 0
    with _install_lock(state_dir, blocking=blocking):
        return _restore(state_dir)


def run(
    state_dir: Path,
    work: Callable[[], None],
    claude_home: Path | None = None,
    after: Callable[[], None] = lambda: None,
) -> int:
    """Run *work*, then *after*, under the reinstall lock; with *claude_home*, put the removed install back if *work*
    does not finish, and hold the install lock from the snapshot until *work* finished or the old install is back.

    Any snapshot a killed reinstall left is restored first. Waits at most LOCK_WAIT_S for another reinstall and
    raises LockBusy naming its holder. Returns how many paths the leftover restore put back.
    """
    with _held(state_dir, LOCK_WAIT_S):
        restored = _restore_leftover(state_dir, blocking=True)
        if claude_home is None:
            work()
        else:
            with _install_lock(state_dir):
                _take(state_dir, targets(claude_home, state_dir))
                try:
                    work()
                except BaseException:
                    _restore(state_dir)
                    raise
                discard(state_dir)
        after()
        return restored


def recover(state_dir: Path) -> int:
    """Restore a snapshot whose reinstall died; while a reinstall or an install runs it is left alone."""
    if fcntl is None or not _manifest(state_dir).exists():
        return 0
    try:
        with _held(state_dir, 0):
            return _restore_leftover(state_dir, blocking=False)
    except (LockBusy, BlockingIOError):
        return 0
