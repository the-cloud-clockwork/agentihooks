"""The worker image the lab wants, read at each use, so a release changes it without a restart of the scheduler."""

import logging
from collections.abc import Mapping
from dataclasses import replace
from functools import cache
from pathlib import Path
from threading import Lock

from scripts.ci_lab import contract
from scripts.ci_lab.digests import LOCKFILE, Toolchain
from scripts.ci_mutation.stats_cache import CONSTRAINTS, EXCLUDES

__all__ = ["IMAGE", "WorkerImage", "keyed", "shared"]

IMAGE = "CI_LAB_IMAGE"


class WorkerImage:
    """The content of the file the environment names, or its image setting when it names none. A missing, unreadable or
    empty file keeps the last value read, which starts as the setting, since an empty image would change unit keys and
    hide stale workers; each loss of the file is logged once. Threads share a reader, one read at a time."""

    def __init__(self, environ: Mapping[str, str]) -> None:
        self.file = environ.get(contract.IMAGE_FILE, "")
        self.last = environ.get(IMAGE, "")
        self.lost = False
        self._reading = Lock()

    def __call__(self) -> str:
        if not self.file:
            return self.last
        with self._reading:
            try:
                found = Path(self.file).read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError):
                found = ""
            if not found and not self.lost:
                logging.getLogger(__name__).warning("no worker image in %s; keeping %s", self.file, self.last)
            self.last, self.lost = found or self.last, not found
            return self.last


@cache
def _reader(file: str, setting: str) -> WorkerImage:
    return WorkerImage({contract.IMAGE_FILE: file, IMAGE: setting})


def shared(environ: Mapping[str, str]) -> WorkerImage:
    """Return the process's one reader of the image the environment names, so the leases and the expander keep the same
    last value once the file is gone."""
    return _reader(environ.get(contract.IMAGE_FILE, ""), environ.get(IMAGE, ""))


def keyed(toolchain: Toolchain, image: str, files: Mapping[str, str]) -> Toolchain:
    """Return the toolchain a head's units are keyed on: one read of the wanted worker image and the head's locks, test
    excludes and test constraints."""
    return replace(
        toolchain,
        lockfile=files.get(LOCKFILE, ""),
        pyproject=files.get("pyproject.toml", ""),
        image=image,
        excludes=files.get(EXCLUDES, ""),
        constraints=files.get(CONSTRAINTS, ""),
    )
