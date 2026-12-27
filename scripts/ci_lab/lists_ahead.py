"""The dependency manifest of a head that waits, read beside the scheduler pass before the head's start needs it.

A dev grade read it on the only pass thread, 4.6 and 11.0 of the 128 and 151 seconds two starts took on 27 December 2026.
"""

import logging
from collections.abc import Callable, Iterable
from concurrent.futures import wait

from scripts.ci_lab.beside import LOGGER_NAME, Beside
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.manifests import SEARCH_WAIT_S, FetchPending
from scripts.ci_lab.units import Priority

__all__ = ["Ahead", "Reader", "settled"]

Reader = Callable[[GradeRequest], Callable[[], object]]


def settled(read: Callable[[], object]) -> None:
    """Read a manifest, once more when the search the first try found under way ended, so its next reader finds it
    kept."""
    try:
        read()
    except FetchPending as pending:
        if pending.search is None:
            raise
        wait([pending.search], SEARCH_WAIT_S)
        read()


class Ahead:
    """Reads one manifest at a time on a thread. `reader` prepares the read of a head in the pass, which alone fetches
    into the git mirror, and returns the read itself. Without a reader nothing is read ahead. A read that fails is
    logged and one that cannot be prepared is not tried again for the same base; the head's start reads the manifest
    itself."""

    def __init__(self, reader: Reader | None = None) -> None:
        self.reader = reader
        self.beside = Beside()
        self.failed_base = ""

    def __call__(self, requests: Iterable[GradeRequest]) -> None:
        """Begin the read of the first head that gets test units and names a base, unless one still runs."""
        wanted = next((each for each in requests if each.tier >= Priority.QUEUE and each.base), None)
        self.beside.room()
        if self.reader is None or wanted is None or self.beside.waiting or wanted.base == self.failed_base:
            return
        failed = f"cannot read the manifest of {wanted.head} ahead"
        try:
            read = self.reader(wanted)
        except Exception as error:
            self.failed_base = wanted.base
            logging.getLogger(LOGGER_NAME).warning("%s: %s", failed, type(error).__name__)
            return
        self.beside.run(read, failed)
