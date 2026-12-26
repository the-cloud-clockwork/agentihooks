"""Work the CI lab scheduler does beside its pass, so a slow store or GitHub holds no new commit."""

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

__all__ = ["LOGGER_NAME", "WAITING", "Beside"]

LOGGER_NAME = "scripts.ci_lab.scheduler"
WAITING = 300


class Beside:
    """One thread that runs tasks in the order they were handed over. Whoever hands them over asks `room` first, so at
    most `WAITING` of them wait."""

    def __init__(self) -> None:
        self.pool = ThreadPoolExecutor(1)
        self.waiting: list[Future[None]] = []

    def room(self) -> bool:
        """Whether fewer than `WAITING` tasks wait or run."""
        self.waiting = [each for each in self.waiting if not each.done()]
        return len(self.waiting) < WAITING

    def run(self, task: Callable[[], object], failed: str) -> None:
        """Hand over a task; one that raises is logged as `failed` with its error and the next one runs."""
        self.waiting.append(self.pool.submit(self._run, task, failed))

    def _run(self, task: Callable[[], object], failed: str) -> None:
        try:
            task()
        except Exception as error:
            logging.getLogger(LOGGER_NAME).warning("%s: %s: %s", failed, type(error).__name__, error)
