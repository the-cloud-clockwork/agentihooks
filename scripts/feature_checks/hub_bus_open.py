"""Live check that a starting hub opens the bus of every swarm before it reports ready, asked of the installed hub with
a bus made up to open slowly and to leave one swarm closed."""

import io
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from types import SimpleNamespace
from typing import Any, cast

OPENING_S = 0.2
CLOSED = "probe-closed"


def before_ready() -> bool:
    """Whether the serving file is missing until the opening ends, comes with one swarm closed, and the log names it."""
    from scripts.hub import runner

    with TemporaryDirectory() as folder:
        mark = Path(folder) / "serving"
        early: list[bool] = []

        def slowly(within_s: float) -> dict[str, str]:
            sleep(min(OPENING_S, within_s))
            early.append(mark.exists())
            return {CLOSED: "no quorum"}

        log = io.StringIO()
        with redirect_stderr(log):
            runner.report_ready(cast(Any, SimpleNamespace(open_swarms=slowly)), str(mark))
        return early == [False] and mark.is_file() and CLOSED in log.getvalue()
