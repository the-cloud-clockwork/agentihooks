from collections.abc import Callable
from typing import Any


def _back(snapshots: Any, since: int) -> bool:
    return bool(snapshots) and since >= 0


class Waits:
    class Reconciler:
        # ruleid: hub-follows-resume-orders
        def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
            if not guard():
                return
            self._pass(guard)

        def _pass(self, guard: Callable[[], bool]) -> None:
            guard()


class Follows:
    class Reconciler:
        # ok: hub-follows-resume-orders
        def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
            if not guard():
                return
            if _back({}, 0):
                self._pass(guard)
            self._follow(guard)

        def _pass(self, guard: Callable[[], bool]) -> None:
            guard()

        def _follow(self, guard: Callable[[], bool]) -> None:
            guard()


class Another:
    # ok: hub-follows-resume-orders
    def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
        guard()
