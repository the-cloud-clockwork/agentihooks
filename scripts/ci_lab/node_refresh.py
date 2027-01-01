"""Whether the node cache refreshed a worker's node mirror: the wait a unit takes before it asks the mirror again for a
head the mirror refused, since a head pushed within the last minute arrives only with the next refresh."""

import time
from collections.abc import Callable
from pathlib import Path

from scripts.ci_lab.metrics import FETCHED_AT

__all__ = ["POLL_S", "WAIT_S", "refreshed"]

WAIT_S = 150.0
POLL_S = 1.0


def _stamp(node: Path) -> str:
    try:
        return (node / FETCHED_AT).read_text()
    except OSError:
        return ""


def refreshed(
    node: Path,
    wait_s: float = WAIT_S,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Wait until the node cache stamps a new refresh of the mirror, at most wait_s, and say whether it did; a mirror
    with no stamp has no node cache to wait for and answers False at once."""
    before = _stamp(node)
    if not before:
        return False
    until = clock() + wait_s
    while clock() < until:
        sleep(POLL_S)
        if _stamp(node) != before:
            return True
    return False
