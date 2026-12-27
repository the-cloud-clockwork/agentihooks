from __future__ import annotations

import fcntl
import os
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from uuid import UUID

from scripts.ci_lab import contract
from scripts.scheduler.process_interval import Interval

ROOT = "CI_LAB_CACHE_ROOT"
LIMIT = "CI_LAB_CACHE_LIMIT_BYTES"
POD_UID = "CI_LAB_CACHE_POD_UID"
SCAN_SECONDS = 10.0
MARKER = "ci-lab-cache-v1\n"
WALKS = Path("store/walks")
_pid = os.getpid
_uid = os.getuid
_terminate = os._exit


class PolicyError(ValueError):
    pass


def _pod(value: str) -> bool:
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _marked(directory: Path) -> bool:
    marker = directory / ".owner"
    try:
        info = directory.lstat()
        owner = marker.lstat()
        return (
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == _uid()
            and stat.S_ISREG(owner.st_mode)
            and owner.st_uid == _uid()
            and marker.read_text() == MARKER
        )
    except FileNotFoundError:
        return False


def _configuration(environ: Mapping[str, str], required: bool) -> tuple[Path, int, str] | None:
    values = tuple(environ.get(name, "") for name in (ROOT, LIMIT, POD_UID))
    if not any(values) and not required:
        return None
    if not all(values):
        raise PolicyError(f"{ROOT}, {LIMIT} and {POD_UID} must all be set")
    directory, limit, pod = values
    if not limit.isascii() or not limit.isdecimal() or int(limit) <= 0 or not _pod(pod):
        raise PolicyError(f"{LIMIT} must be positive decimal bytes and {POD_UID} must be a Pod UUID")
    root = Path(directory)
    try:
        info = root.lstat()
        safe = (
            root.is_absolute()
            and root.resolve(strict=True) == root
            and stat.S_ISDIR(info.st_mode)
            and info.st_uid == _uid()
            and not info.st_mode & 0o022
        )
        owned = _marked(root)
        empty = not any(path.name != ".lock" for path in root.iterdir()) if safe and not owned else False
    except OSError as exc:
        raise PolicyError(f"{ROOT} cannot be inspected: {exc}") from exc
    if _pid() != 1 or not safe or not (owned or empty):
        raise PolicyError(f"{ROOT} requires PID one and an owned private directory")
    return root, int(limit), pod


def _directory(path: Path) -> None:
    path.mkdir(mode=0o750, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != _uid() or info.st_mode & 0o022:
        raise PolicyError(f"unsafe cache directory: {path}")


def _invalid(generation: Path) -> bool:
    marker = generation / ".invalid"
    return marker.exists() or marker.is_symlink()


def _folder(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def _readable(mirror: Path) -> bool:
    """Return whether the folder is itself a git repository, no checkout of one, in which git reads the object of every
    ref, which opens each pack a fetch wrote and finds a cut one."""
    command = ["git", f"--git-dir={mirror}", "for-each-ref", "--format=%(objecttype)"]
    return subprocess.run(command, stdout=subprocess.DEVNULL).returncode == 0


def _connected(store: Path) -> bool:
    """Return whether every mirror of the store holds all commits and trees its refs reach, which takes git half a
    minute on this repository, so only a failed fetch asks for it."""
    check = ["fsck", "--connectivity-only", "--no-dangling"]
    mirrors = [mirror for mirror in store.iterdir() if (mirror / "objects").is_dir()]
    return all(subprocess.run(["git", f"--git-dir={mirror}", *check]).returncode == 0 for mirror in mirrors)


def _adopt(previous: Path, generation: Path) -> None:
    """Move the readable git mirrors of an earlier Pod's healthy generation into this Pod's, without the lock files a
    killed git left, which refuse every later fetch; the root lock shows that no git still runs in them."""
    if _invalid(previous) or not _folder(previous / "store"):
        return
    for mirror in sorted((previous / "store").iterdir()):
        target = generation / "store" / mirror.name
        if _folder(mirror) and not target.exists() and _readable(mirror):
            for stale in list(mirror.rglob("*.lock")):
                stale.unlink()
            mirror.rename(target)


def _take_facts(previous: Path, generation: Path) -> None:
    """Move the kept facts of source files of an earlier Pod's healthy generation into this Pod's, unread, so the start
    waits for no parse: each line names the content and the reader it is from, and a broken line is read again."""
    walks, taken = previous / WALKS, generation / WALKS
    if _invalid(previous) or not _folder(previous / "store") or not _folder(walks):
        return
    for file in sorted(walks.glob("*.facts")):
        target = taken / file.name
        if file.is_file() and not file.is_symlink() and not target.exists():
            _directory(taken)
            file.rename(target)


def _remove(generation: Path) -> None:
    """Delete a generation with its invalid mark set first and its owner mark last, so the next start takes nothing from
    what a killed deletion left and removes the rest."""
    marks = [generation / ".invalid", generation / ".owner"]
    if not _invalid(generation):
        marks[0].touch()
    for entry in list(generation.iterdir()):
        if _folder(entry):
            shutil.rmtree(entry)
        elif entry not in marks:
            entry.unlink()
    for mark in marks:
        mark.unlink(missing_ok=True)
    generation.rmdir()


def _drop_empty(root: Path) -> None:
    """Remove each empty Pod folder of this user, which a kill between making or deleting a generation and its owner
    mark leaves."""
    for left in list(root.iterdir()):
        if _pod(left.name) and _folder(left) and left.lstat().st_uid == _uid() and not any(left.iterdir()):
            left.rmdir()


def _generation(root: Path, pod: str) -> Path:
    if not _marked(root):
        (root / ".owner").write_text(MARKER)
    _drop_empty(root)
    generation = root / pod
    if generation.exists() or generation.is_symlink():
        if not _marked(generation):
            raise PolicyError("current cache generation is not owned")
        if _invalid(generation):
            _remove(generation)
    if not generation.exists():
        generation.mkdir(mode=0o750)
        (generation / ".owner").write_text(MARKER)
    _directory(generation / "node")
    _directory(generation / "store")
    for previous in list(root.iterdir()):
        if previous.name != pod and _pod(previous.name) and _marked(previous):
            _adopt(previous, generation)
            _take_facts(previous, generation)
            _remove(previous)
    return generation


def _prepare(root: Path, pod: str, limit: int) -> Path:
    generation = _generation(root, pod)
    if allocated_bytes(root) > limit:
        _remove(generation)
        generation = _generation(root, pod)
        if allocated_bytes(root) > limit:
            raise PolicyError("cache root exceeds its limit after owned generation reset")
    return generation


@contextmanager
def _owned(root: Path, pod: str, limit: int) -> Generator[Path, None, None]:
    try:
        descriptor = os.open(root / ".lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise PolicyError(f"cache ownership lock cannot be opened: {exc}") from exc
    with os.fdopen(descriptor, "r+") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != _uid() or info.st_nlink != 1 or info.st_mode & 0o022:
            raise PolicyError("cache ownership lock is unsafe")
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise PolicyError("cache already has an owner") from exc
        try:
            generation = _prepare(root, pod, limit)
        except OSError as exc:
            raise PolicyError(f"cache generation cannot be prepared: {exc}") from exc
        yield generation


def _walk_error(error: OSError) -> None:
    if not isinstance(error, FileNotFoundError):
        raise error


def allocated_bytes(root: Path) -> int:
    seen: set[tuple[int, int]] = set()
    total = 0
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for _path, directories, files, directory in os.fwalk(".", dir_fd=descriptor, onerror=_walk_error):
            for name in (".", *directories, *files):
                try:
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                key = info.st_dev, info.st_ino
                if key not in seen:
                    seen.add(key)
                    total += info.st_blocks * 512
    finally:
        os.close(descriptor)
    return total


def _invalidate(generation: Path, reason: str) -> None:
    try:
        with (generation / ".invalid").open("w") as marker:
            marker.write(reason)
            marker.flush()
            os.fsync(marker.fileno())
        print(f"ci-lab cache invalidated: {reason}", file=sys.stderr, flush=True)
    finally:
        _terminate(1)


def _check_budget(root: Path, generation: Path, limit: int) -> None:
    try:
        used = allocated_bytes(root)
    except OSError as exc:
        _invalidate(generation, f"measurement failed: {exc}")
        return
    if used > limit:
        _invalidate(generation, f"allocated {used} bytes exceeds {limit}")


def run(
    start: Callable[[Mapping[str, str]], int],
    environ: Mapping[str, str],
    *,
    required: bool = False,
) -> int:
    """Return what start answers over this Pod's cache generation, or over environ without a policy. A failed git call
    that ends start marks the generation invalid, so the next start does not read a mirror that may be damaged. An
    outage says nothing about the mirrors, so a failed listing never does, and a failed fetch only when git finds an
    object missing."""
    configuration = _configuration(environ, required)
    if configuration is None:
        return start(environ)
    root, limit, pod = configuration
    with _owned(root, pod, limit) as generation:
        resolved = dict(environ) | {
            contract.GIT_MIRROR: str(generation / "node"),
            "CI_LAB_MIRROR_STORE": str(generation / "store"),
        }
        watcher = Interval(partial(_check_budget, root, generation, limit), every=SCAN_SECONDS)
        watcher.start()
        try:
            return start(resolved)
        except subprocess.CalledProcessError as error:
            if "ls-remote" not in error.cmd and ("fetch" not in error.cmd or not _connected(generation / "store")):
                (generation / ".invalid").touch()
            raise
        finally:
            try:
                watcher.close()
            except Exception as exc:
                _invalidate(generation, f"monitor shutdown failed: {exc}")
