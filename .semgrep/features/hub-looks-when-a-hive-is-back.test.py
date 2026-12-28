from collections.abc import Callable
from typing import Any


def _back(snapshots: Any, since: int) -> bool:
    return bool(snapshots) and since >= 0


class WaitsForItsInterval:
    class Reconciler:
        # ruleid: hub-looks-when-a-hive-is-back
        def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
            if self._due():
                self._pass(guard)
            self._follow(guard)

        def _due(self) -> bool:
            return True

        def _pass(self, guard: Callable[[], bool]) -> None:
            guard()

        def _follow(self, guard: Callable[[], bool]) -> None:
            guard()


class LooksWhenAHiveIsBack:
    class Reconciler:
        # ok: hub-looks-when-a-hive-is-back
        def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
            due = self._due()
            if due or _back({}, 0):
                self._pass(guard)
            self._follow(guard)

        def _due(self) -> bool:
            return True

        def _pass(self, guard: Callable[[], bool]) -> None:
            guard()

        def _follow(self, guard: Callable[[], bool]) -> None:
            guard()

