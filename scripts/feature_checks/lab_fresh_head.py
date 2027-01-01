"""Live check that a worker of the installed CI lab waits for its node mirror's next refresh before it ends a fresh head
as unserved, asked of the pod's trees over a mirror that gets the head with a given refresh, with stand ins for the
test packages the executors load, since a session's machine may lack them."""

import importlib
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from scripts.feature_checks import loaded_modules

HEAD = "a" * 40
NODE = Path("/node")


class _Worktrees:
    """Worktrees whose mirror refuses the head until the given refresh, counting each lease."""

    def __init__(self, arrives: int) -> None:
        self.arrives = arrives
        self.refreshes = 0
        self.leases = 0
        self.mirror = type("Mirror", (), {"node": NODE})()

    def lease(self, head: str, sealed: bool = True) -> tuple[Path, bool]:
        from scripts.ci_lab.worktrees import Unserved

        self.leases += 1
        if self.refreshes < self.arrives:
            raise Unserved(128, ["git", "fetch"], stderr="upload-pack: not our ref")
        return NODE / head, True

    def release(self, head: str, sealed: bool = True) -> None:
        return None


def _asked(arrives: int, fresh: bool) -> tuple[bool, int, int]:
    with loaded_modules.lent({name: MagicMock() for name in loaded_modules.absent()}):
        executors: Any = importlib.import_module("scripts.ci_lab.executors")
        unserved: Any = importlib.import_module("scripts.ci_lab.worktrees").Unserved
        found: Any = _Worktrees(arrives)

        def refreshed(node: Path) -> bool:
            found.refreshes += int(node == NODE)
            return fresh

        def watch(node: Path) -> Callable[[], bool]:
            return partial(refreshed, node)

        try:
            with executors.Trees(found, watch=watch).shared(HEAD) as ((tree,), _):
                cut = tree == NODE / HEAD
        except unserved:
            cut = False
    return cut, found.refreshes, found.leases


def waited() -> bool:
    """Whether a head that arrives with the next refresh is cut after one wait, a head that never arrives is refused
    after two, and a mirror that was not refreshed is asked once and refused."""
    return _asked(1, True) == (True, 1, 2) and _asked(9, True) == (False, 2, 3) and _asked(9, False) == (False, 1, 1)
