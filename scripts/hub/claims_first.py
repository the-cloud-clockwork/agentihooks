"""The loops of a hub wait while the hub answers a claim itself, since all its threads share one interpreter."""

import threading
from collections.abc import Generator
from contextlib import contextmanager

GIVE_WAY_S = 4.0


class ClaimsFirst:
    """How many claims this process answers now, and the wait of a loop for the last of them."""

    def __init__(self) -> None:
        self._claims = 0
        self._changed = threading.Condition()

    @contextmanager
    def answering(self) -> Generator[None]:
        with self._changed:
            self._claims += 1
        try:
            yield
        finally:
            with self._changed:
                self._claims -= 1
                self._changed.notify_all()

    def give_way(self) -> None:
        """Waits until no claim is being answered, at most GIVE_WAY_S, so a claim that never ends stops no loop."""
        with self._changed:
            self._changed.wait_for(lambda: not self._claims, GIVE_WAY_S)


CLAIMS = ClaimsFirst()
