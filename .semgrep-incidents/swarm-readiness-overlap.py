from threading import Lock
from typing import Protocol


class ReadinessCheck(Protocol):
    def check(self) -> bool: ...


def refused_overlap() -> bool:
    class Probe(ReadinessCheck):
        def __init__(self) -> None:
            self.running = Lock()

        def check(self) -> bool:
            # ruleid: swarm-readiness-overlap
            if not self.running.acquire(blocking=False):
                return False
            self.running.release()
            return True

    return Probe().check()


def shared_deadline() -> bool:
    class Probe(ReadinessCheck):
        def __init__(self) -> None:
            self.running = Lock()

        def check(self) -> bool:
            # ok: swarm-readiness-overlap
            if not self.running.acquire(timeout=4):
                return False
            self.running.release()
            return True

    return Probe().check()


def unrelated_nonblocking_lock() -> bool:
    class Admission(ReadinessCheck):
        def __init__(self) -> None:
            self.running = Lock()

        def check(self) -> bool:
            # ok: swarm-readiness-overlap
            if not self.running.acquire(blocking=False):
                return False
            self.running.release()
            return True

    return Admission().check()
