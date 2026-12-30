"""Live check that the lanes of a hive share one walk of the process table, and that a decision walks it anew."""


def reads_once() -> bool:
    """Whether four headroom readings of the installed hive service walk the process table once, and a fifth made for a
    decision walks it again."""
    from pathlib import Path
    from unittest.mock import patch

    from hooks.context import account_sessions
    from scripts.hive import headroom
    from scripts.hive.process_table import TABLE, Processes

    empty: Processes = {"claude": {}, "codex": {}}
    with patch.object(account_sessions, "local_processes", return_value=empty) as walk, TABLE.serve():
        for _ in range(4):
            headroom.measure(0, Path("/proc"))
        shared = walk.call_count
        with TABLE.anew():
            headroom.measure(0, Path("/proc"))
        return (shared, walk.call_count) == (1, 2)
