import threading
from collections.abc import Callable

from . import lock_timing, request_metrics


class LedgerLock:
    def __init__(self) -> None:
        self.state = threading.Condition()
        self.whole = False
        self.waiting = 0
        self.held = set()
        self.holders: dict[str | None, lock_timing.Holder] = {}

    def acquire(self, blocking: bool = True) -> bool:
        with self.state:
            if not blocking and (self.whole or self.held):
                return False
            self.waiting += 1
            try:
                self.wait(self.free, self.blocker)
            finally:
                self.waiting -= 1
            self.whole = True
            self.holders[None] = lock_timing.Holder()
        return True

    def release(self) -> None:
        with self.state:
            if not self.whole:
                raise RuntimeError("release unlocked lock")
            self.whole = False
            self.holders.pop(None, None)
            self.state.notify_all()

    def wait(self, free: Callable[[], bool], blocker: Callable[[], lock_timing.Holder | None]) -> None:
        """Wait until ``free``, and tell the running request each holder this wait stood behind."""
        if free():
            return
        queue = lock_timing.Queue()

        def looked() -> bool:
            granted = free()
            queue.behind(None if granted else blocker())
            return granted

        self.state.wait_for(looked)
        request_metrics.behind(queue.seen)

    def blocker(self) -> lock_timing.Holder | None:
        return self.holders.get(None) or next(iter(self.holders.values()), None)

    def free(self) -> bool:
        return not self.whole and not self.held

    def locked(self) -> bool:
        with self.state:
            return not self.free()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()

    def ledger(self, slug: str) -> "Ledger":
        return Ledger(self, slug)


class Ledger:
    def __init__(self, lock: LedgerLock, slug: str) -> None:
        self.lock, self.slug = lock, slug

    def free(self) -> bool:
        return not self.lock.whole and not self.lock.waiting and self.slug not in self.lock.held

    def blocker(self) -> lock_timing.Holder | None:
        return self.lock.holders.get(self.slug) or self.lock.blocker()

    def acquire(self) -> bool:
        lock = self.lock
        with lock.state:
            lock.wait(self.free, self.blocker)
            lock.held.add(self.slug)
            lock.holders[self.slug] = lock_timing.Holder()
        return True

    def release(self) -> None:
        lock = self.lock
        with lock.state:
            lock.held.discard(self.slug)
            lock.holders.pop(self.slug, None)
            lock.state.notify_all()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()
