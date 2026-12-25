"""Open readiness checks the store of the swarm's keys within a bounded wait."""

import threading
from time import monotonic
from typing import Any


def available(client: Any) -> bool:
    from scripts.storage.errors import StoreError

    try:
        return bool(client.answers())
    except StoreError:
        return False


class Probe:
    def __init__(self, client: Any) -> None:
        self.client = client
        self.running = threading.Lock()
        self.worker: threading.Thread | None = None
        self.outcome: list[bool]

    def check(self) -> bool:
        deadline = monotonic() + 4
        if not self.running.acquire(timeout=max(0, deadline - monotonic())):
            return False
        try:
            if self.worker is None or not self.worker.is_alive():
                outcome = [False]

                def ping() -> None:
                    outcome[0] = available(self.client)

                self.worker = threading.Thread(target=ping, daemon=True)
                self.outcome = outcome
                self.worker.start()
            worker = self.worker
            outcome = self.outcome
        finally:
            self.running.release()

        worker.join(timeout=max(0, deadline - monotonic()))
        return not worker.is_alive() and outcome[0]
