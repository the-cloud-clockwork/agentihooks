from collections import deque

from hooks.proc import Process


def _pane_descendants(pending: deque[int], found: Process, session: int, visited: set[int]) -> None:
    # ruleid: quick-program-descendant-traversal
    if found.pid not in visited and found.sid == session:
        visited.add(found.pid)
        pending.append(found.pid)


def _pane_descendants(pending: deque[int], found: Process, session: int) -> None:
    # ruleid: quick-program-descendant-traversal
    if found.sid == session:
        pending.append(found.pid)


def _pane_descendants(
    pending: deque[int], found: Process, session: int, visited: set[int], owned: set[int]
) -> None:
    # ok: quick-program-descendant-traversal
    if found.pid not in visited:
        visited.add(found.pid)
        if found.sid == session:
            owned.add(found.pid)
        pending.append(found.pid)
