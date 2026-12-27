"""Work through many texts on the processors a job may use, while their owner goes on and takes each one it needs.

The owner never waits for a text no process has begun: it works through the share of that text itself. When a process
ends, the owner works through every text that is left.
"""

import gc
import multiprocessing
import os
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from scripts import ci_cpu_quota

PROCESSES = 4
SHARE = 8


def processes() -> int:
    return min(PROCESSES, ci_cpu_quota.worker_count(len(os.sched_getaffinity(0)), ci_cpu_quota.quota_cpus()))


class Ahead[T]:
    """The texts under work, by name. Work answers None for a text it can make nothing of."""

    def __init__(self, work: Callable[[list[str]], list[T | None]]) -> None:
        self.work = work
        self.running: ProcessPoolExecutor | None = None
        self.shares: dict[str, tuple[Future[list[T | None]], dict[str, str]]] = {}

    def start(self, texts: dict[str, str]) -> None:
        """Begin with the first texts. A job of one processor leaves them all to their owner."""
        if (count := processes()) < 2 or not texts:
            return
        spawned = multiprocessing.get_context("spawn")
        self.running = ProcessPoolExecutor(count, mp_context=spawned, initializer=gc.disable)
        names = list(texts)
        try:
            for start in range(0, len(names), SHARE):
                share = {name: texts[name] for name in names[start : start + SHARE]}
                future = self.running.submit(self.work, list(share.values()))
                self.shares.update(dict.fromkeys(share, (future, share)))
        except (BrokenProcessPool, OSError) as error:
            self.end(error)

    def take(self, name: str) -> dict[str, T | None]:
        """Return what came of the share a text is in, nothing for a text that is not under work."""
        if name not in self.shares:
            return {}
        future, share = self.shares[name]
        for each in share:
            del self.shares[each]
        if not future.cancel():
            try:
                return dict(zip(share, future.result()))
            except (BrokenProcessPool, OSError) as error:
                self.end(error)
        return dict(zip(share, self.work(list(share.values()))))

    def end(self, error: BaseException) -> None:
        print(f"The processes that read ahead ended, so the rest is read here: {error}")
        self.close()

    def close(self) -> None:
        self.shares = {}
        if self.running is not None:
            self.running.shutdown(cancel_futures=True)
            self.running = None
