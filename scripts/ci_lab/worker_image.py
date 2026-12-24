"""The worker image the lab wants, read at each use, so a release changes it without a restart of the scheduler."""

import logging
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from scripts.ci_lab import contract
from scripts.ci_lab.digests import LOCKFILE, Toolchain

__all__ = ["IMAGE", "WorkerImage", "keyed"]

IMAGE = "CI_LAB_IMAGE"


class WorkerImage:
    """The content of the file the environment names, or its image setting when it names none. A missing, unreadable or
    empty file keeps the last value read, which starts as the setting, since an empty image would change unit keys and
    hide stale workers; each loss of the file is logged once."""

    def __init__(self, environ: Mapping[str, str]) -> None:
        self.file = environ.get(contract.IMAGE_FILE, "")
        self.last = environ.get(IMAGE, "")
        self.lost = False

    def __call__(self) -> str:
        if not self.file:
            return self.last
        try:
            found = Path(self.file).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            found = ""
        if found:
            self.last, self.lost = found, False
            return found
        if not self.lost:
            self.lost = True
            logging.getLogger(__name__).warning("no worker image in %s; keeping %s", self.file, self.last)
        return self.last


def keyed(toolchain: Toolchain, image: str, files: Mapping[str, str]) -> Toolchain:
    """Return the toolchain a head's units are keyed on: one read of the wanted worker image and the head's locks."""
    return replace(toolchain, lockfile=files.get(LOCKFILE, ""), pyproject=files.get("pyproject.toml", ""), image=image)
