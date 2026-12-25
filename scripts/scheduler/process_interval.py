import math
import threading
from collections.abc import Callable

STOP_SECONDS = 15


class Interval:
    def __init__(self, callback: Callable[[], None], *, every: float, at_once: bool = False) -> None:
        if not math.isfinite(every) or every <= 0:
            raise ValueError("an interval must be positive and finite")
        self.callback, self.every, self.at_once = callback, every, at_once
        self._stop = threading.Event()
        self._error = None
        self._worker = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._worker.start()

    def _run(self) -> None:
        pause = 0.0 if self.at_once else self.every
        try:
            while not self._stop.wait(pause):
                self.callback()
                pause = self.every
        except Exception as error:
            self._error = error

    def check(self) -> None:
        if self._error is not None:
            raise self._error

    def signal_stop(self) -> None:
        """Ask the interval to stop before its next callback; never joins its thread and never raises."""
        self._stop.set()

    def close(self) -> None:
        self._stop.set()
        self._worker.join(timeout=STOP_SECONDS)
        if self._worker.is_alive():
            raise RuntimeError("scheduled interval did not stop")
        self.check()
