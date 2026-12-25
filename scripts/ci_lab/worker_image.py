"""The worker image the lab wants, followed from a file so that a new image needs no scheduler restart."""

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path

from scripts.ci_lab import contract
from scripts.ci_lab.digests import LOCKFILE, Toolchain

__all__ = ["WorkerImage", "keyed"]


class WorkerImage:
    """Reads the wanted worker image: at each call the stripped content of the file CI_LAB_IMAGE_FILE names, or
    CI_LAB_IMAGE when it names none. A file that is missing, unreadable or empty keeps the last value read, then
    CI_LAB_IMAGE, then empty, and its loss is logged once."""

    def __init__(self, environ: Mapping[str, str]) -> None:
        self._file = environ.get(contract.IMAGE_FILE, "")
        self._last = environ.get(contract.IMAGE, "")
        self._lost = False

    def __call__(self) -> str:
        if not self._file:
            return self._last
        try:
            found = Path(self._file).read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            found = ""
        if found:
            self._last = found
        elif not self._lost:
            logging.getLogger(__name__).warning("no worker image in %s; keeping %s", self._file, self._last)
        self._lost = not found
        return found or self._last


def keyed(toolchain: Toolchain, image: Callable[[], str], head: Mapping[str, str]) -> Toolchain:
    """Return the toolchain every unit of one expansion is keyed on: the image read once and the head's lock files."""
    lockfile, pyproject = head.get(LOCKFILE, ""), head.get("pyproject.toml", "")
    return replace(toolchain, image=image(), lockfile=lockfile, pyproject=pyproject)
