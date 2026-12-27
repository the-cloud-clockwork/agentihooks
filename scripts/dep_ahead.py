"""Work through many texts on the processors a job may use, for a caller that can do any of them itself.

A pool starts with the first step of MANY texts, so that a small one costs no process, and helps with every later step
of SOME. It answers None for a text it did not work through, and for all of them once it broke.
"""

import gc
import multiprocessing
import os
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from scripts import ci_cpu_quota

PROCESSES = 4
MANY = 64
SOME = 8
SHARES = 8


def processes() -> int:
    return min(PROCESSES, ci_cpu_quota.worker_count(len(os.sched_getaffinity(0)), ci_cpu_quota.quota_cpus()))


class Pool[T]:
    def __init__(self, work: Callable[[list[str]], list[T | None]]) -> None:
        self.work = work
        self.least = MANY
        self.running: ProcessPoolExecutor | None = None

    def read(self, texts: Sequence[str]) -> list[T | None]:
        found: list[T | None] = [None] * len(texts)
        if len(texts) < self.least or (count := processes()) < 2:
            return found
        order = sorted(range(len(texts)), key=lambda index: -len(texts[index]))
        shares = [order[start :: count * SHARES] for start in range(count * SHARES)]
        try:
            if self.running is None:
                spawned = multiprocessing.get_context("spawn")
                self.running = ProcessPoolExecutor(count, mp_context=spawned, initializer=gc.disable)
                self.least = SOME
            given = [[texts[index] for index in share] for share in shares if share]
            for share, done in zip(shares, self.running.map(self.work, given)):
                for index, one in zip(share, done):
                    found[index] = one
        except (BrokenProcessPool, OSError) as error:
            print(f"The processes that read ahead ended, so the files are read here: {error}")
            self.close()
            self.least = len(texts) + 10**9
        return found

    def close(self) -> None:
        if self.running is not None:
            self.running.shutdown(cancel_futures=True)
            self.running = None
