"""The loops of a hub wait while the hub answers a claim itself, since all its threads share one interpreter."""

import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager

GIVE_WAY_S = 8.0


class ClaimsFirst:
    """How many claims this process answers now. Its loops give way for at most GIVE_WAY_S in one go and then run at
    least as long as they gave way, so claims without a break stop no loop."""

    def __init__(self) -> None:
        self._claims = 0
        self._since = self._loops_until = 0.0
        self._changed = threading.Condition()

    @contextmanager
    def answering(self) -> Generator[None]:
        with self._changed:
            if not self._claims:
                self._since = max(time.monotonic(), self._loops_until)
            self._claims += 1
        try:
            yield
        finally:
            with self._changed:
                self._claims -= 1
                if not self._claims:
                    given = min(time.monotonic() - self._since, GIVE_WAY_S)
                    self._loops_until = max(self._loops_until, self._since + 2 * given)
                self._changed.notify_all()

    def give_way(self, ended: Callable[[], bool] = lambda: False) -> None:
        """Waits for the claims under way, unless it is the turn of the loops or ENDED tells that the hub stops."""
        with self._changed:
            while self._claims and not ended():
                given = time.monotonic() - self._since
                if not 0 <= given < GIVE_WAY_S:
                    return
                self._changed.wait(GIVE_WAY_S - given)

    def wake(self) -> None:
        """Lets each waiting loop look again whether the hub stops."""
        with self._changed:
            self._changed.notify_all()


CLAIMS = ClaimsFirst()
