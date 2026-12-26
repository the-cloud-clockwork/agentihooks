"""Whether a ref every node mirror fetches reaches a head, asked beside the scheduler pass during its quiet window.

One answer lists every ref of the repository, 2 to 3.5 seconds each on 26 December 2026, and one pass of 103 seconds
spent 24 on twelve of them.
"""

import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

from scripts.ci_lab.manifests import FetchPending

__all__ = ["FRESH_S", "WORKERS", "Reach"]

WORKERS = 2
FRESH_S = 300.0

Check = Callable[[str, str], bool]


def _spent(future: Future[bool]) -> bool:
    """Whether a finished check found no ref or failed, so it answers no head."""
    return future.done() and (future.exception() is not None or not future.result())


class Reach:
    """The answers asked ahead, by repository and head. With `beside`, `ask` runs the check on a thread and a call takes
    its yes for `fresh_s` after it was asked. Any other finished answer is checked again in the call, since a ref may
    appear after the ask, so a head is only ever turned away on a check of its own pass."""

    def __init__(
        self, beside: bool = False, clock: Callable[[], float] = time.monotonic, fresh_s: float = FRESH_S
    ) -> None:
        self.beside = beside
        self.clock = clock
        self.fresh_s = fresh_s
        self.pool = ThreadPoolExecutor(WORKERS)
        self.answers: dict[tuple[str, str], tuple[float, Future[bool]]] = {}

    def ask(self, repo: str, head: str, check: Check) -> None:
        """Start the check of a head that has no answer, or one that found no ref or failed, and forget old answers."""
        if not self.beside:
            return
        now, key = self.clock(), (repo, head)
        self.answers = {
            each: (asked, future)
            for each, (asked, future) in self.answers.items()
            if not future.done() or now - asked < self.fresh_s
        }
        if key not in self.answers or _spent(self.answers[key][1]):
            self.answers[key] = (now, self.pool.submit(check, repo, head))

    def __call__(self, repo: str, head: str, check: Check) -> bool:
        """Return whether a ref reaches the head, or raise FetchPending while the check asked ahead still runs."""
        held = self.answers.get((repo, head))
        if held is None:
            return check(repo, head)
        asked, future = held
        if not future.done():
            raise FetchPending(f"the refs that carry {head} are still listed")
        if not _spent(future) and self.clock() - asked < self.fresh_s:
            return True
        del self.answers[repo, head]
        return check(repo, head)
