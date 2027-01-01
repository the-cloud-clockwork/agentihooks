"""Whether the node cache refreshed a worker's node mirror: the wait a unit takes before it asks the mirror again for a
head the mirror refused, since a head pushed within the last minute arrives only with the next refresh."""

import time
from collections.abc import Callable
from pathlib import Path

from scripts.ci_lab.metrics import FETCHED_AT

__all__ = ["POLL_S", "WAIT_S", "watch"]

WAIT_S = 150.0
POLL_S = 1.0


def _stamp(node: Path) -> str:
    try:
        return (node / FETCHED_AT).read_text()
    except OSError:
        return ""


def watch(
    node: Path,
    wait_s: float = WAIT_S,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Callable[[], bool]:
    """Read the stamp of the mirror's last refresh now and return the wait for a later one: asked, it waits until the
    node cache stamps another refresh, at most wait_s, and says whether it did, at once when that refresh came before
    it was asked; a mirror with no stamp has no node cache to wait for and answers False at once."""
    before = _stamp(node)

    def refreshed() -> bool:
        until = clock() + wait_s
        while before:
            if _stamp(node) != before:
                return True
            if clock() >= until:
                return False
            sleep(POLL_S)
        return False

    return refreshed
