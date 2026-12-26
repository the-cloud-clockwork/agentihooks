"""The steps of a close that follow the saved task. The task is closed by then, so a message server that misses an answer
is asked again for a short time, and what it never took is named for the swarm's next pass instead of raised."""

import time
from collections.abc import Callable, Iterable

from scripts.storage.errors import StoreGone, StoreSilent

RETRY_S, PAUSE_S = 20.0, 1.0
LEFT = "the message server stayed silent, so the swarm's next pass settles {steps}"
Step = tuple[str, Callable[[], object]]


def run(steps: Iterable[Step]) -> dict[str, str]:
    """Run each step, named by what stays open without it, and return ``left`` with the names the server never took.
    All steps share one deadline, and each is tried at least once, also after it."""
    deadline = time.monotonic() + RETRY_S
    left = [name for name, step in steps if not _taken(step, deadline)]
    return {"left": LEFT.format(steps=", ".join(left))} if left else {}


def _taken(step: Callable[[], object], deadline: float) -> bool:
    while True:
        try:
            step()
            return True
        except (StoreGone, StoreSilent):
            if time.monotonic() >= deadline:
                return False
        time.sleep(PAUSE_S)
