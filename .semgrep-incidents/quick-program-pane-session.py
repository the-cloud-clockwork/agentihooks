from collections.abc import Iterable

from hooks.proc import Process


def _pane_members(table: Iterable[Process], session: int) -> list[Process]:
    # ruleid: quick-program-pane-session
    return [found for found in table if found.pgid == session]


def _pane_members(table: Iterable[Process], session: int) -> list[Process]:
    # ok: quick-program-pane-session
    return [found for found in table if found.sid == session]
