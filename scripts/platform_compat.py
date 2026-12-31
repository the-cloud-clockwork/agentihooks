"""Advisory locking and filesystem links that degrade on platforms missing fcntl or symlink privilege."""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
import threading
from collections.abc import Generator
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]


def account_home() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("USERPROFILE") or Path.home())
    import pwd

    return Path(pwd.getpwuid(os.getuid()).pw_dir)


@contextlib.contextmanager
def file_lock(path: Path, *, blocking: bool = True) -> Generator[None]:
    if fcntl is None:
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = open(path, "w")  # noqa: SIM115
    try:
        flags = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, flags)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        fd.close()


_own = threading.local()


@contextlib.contextmanager
def reentrant_file_lock(path: Path, *, blocking: bool = True) -> Generator[None]:
    """The file lock on *path*, which the thread that holds it enters again without waiting."""
    path = path.resolve()
    held: set[Path] = _own.__dict__.setdefault("held", set())
    if path in held:
        yield
        return
    with file_lock(path, blocking=blocking):
        held.add(path)
        try:
            yield
        finally:
            held.discard(path)


def make_link(item: Path, link: Path) -> None:
    try:
        link.symlink_to(item)
    except OSError:
        if item.is_dir():
            shutil.copytree(item, link)
        else:
            shutil.copy2(item, link)
