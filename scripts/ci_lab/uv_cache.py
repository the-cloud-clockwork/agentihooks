"""The lab worker's writable uv cache: a private copy of the node's read only uv cache for offline venv builds.

The node's warmer fills its cache in place and then writes the warmed-lock marker, whose content keys the copy.
"""

import fcntl
import hashlib
import shutil
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from scripts.ci_lab.sandbox import CannotRun

__all__ = ["HEADS", "MARKER", "UNFINISHED", "cache_for", "lent", "lent_for"]

COPIES = "uv-cache"
HEADS = "heads"
MARKER = "warmed-lock"
UNFINISHED = ".tmp"
ATTEMPTS = 2


def _warmed(source: Path) -> bytes:
    try:
        return (source / MARKER).read_bytes()
    except FileNotFoundError:
        raise CannotRun(
            f"uv cache miss: the node uv cache {source} holds no {MARKER} marker, so node warming never finished"
        ) from None


def _stop(error: OSError) -> None:
    raise error


def _copy(source: Path, target: Path) -> None:
    """Copy source to target, which its owner can write, keeping links and execute bits and leaving out the entries
    uv has not finished and the caches of refused heads."""
    for folder, names, files in source.walk(on_error=_stop):
        left_out = {HEADS} if folder == source else set[str]()
        names[:] = [name for name in names if not (name.startswith(UNFINISHED) or name in left_out)]
        made = target / folder.relative_to(source)
        made.mkdir()
        for name in files:
            item, copied = folder / name, made / name
            if item.is_symlink():
                copied.symlink_to(item.readlink())
            elif not name.startswith(UNFINISHED):
                shutil.copyfile(item, copied)
                copied.chmod(item.stat().st_mode & 0o777 | 0o200)


def _lock(copy: Path) -> Path:
    return copy.with_name(f"{copy.name}.lock")


def _prune(copies: Path, current: Path) -> None:
    """Remove every copy but current that no build holds."""
    for old in [path for path in copies.iterdir() if path.is_dir() and path != current]:
        with _lock(old).open("w") as held:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            shutil.rmtree(old)


def cache_for(source: Path, root: Path) -> Path:
    """Return the writable copy of the node uv cache source under root, made once per warming, and remove the older
    copies no build holds.

    Raises CannotRun when the node never finished warming, or when a copy fails or a warming tears it twice.
    """
    copies = root / COPIES
    copies.mkdir(parents=True, exist_ok=True)
    partial, reason = copies / "partial", ""
    with (copies / "copies.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for _ in range(ATTEMPTS):
            warmed = _warmed(source)
            copy = copies / hashlib.sha256(warmed).hexdigest()
            _prune(copies, copy)
            if copy.is_dir():
                return copy
            try:
                _copy(source, partial)
            except OSError as error:
                reason = str(error)
            else:
                if _warmed(source) == warmed:
                    return partial.rename(copy)
                reason = "it was warmed again meanwhile"
            shutil.rmtree(partial, ignore_errors=True)
    raise CannotRun(f"the node uv cache {source} could not be copied: {reason}")


@contextmanager
def lent(source: Path, root: Path) -> Generator[Path, None, None]:
    """Yield the copy cache_for returns, kept from removal until the block ends."""
    while True:
        copy = cache_for(source, root)
        with _lock(copy).open("w") as held:
            fcntl.flock(held, fcntl.LOCK_SH)
            if copy.is_dir():
                yield copy
                return


@contextmanager
def lent_for(source: Path, digest: str, root: Path) -> Generator[Path, None, None]:
    """Yield the copy of the cache the node loaded for the lock of this digest, else of the node's own. A head's copy is
    kept under a folder of its own, so it never displaces the node's."""
    loaded = source / HEADS / digest
    with lent(loaded, root / HEADS) if (loaded / MARKER).is_file() else lent(source, root) as copy:
        yield copy
