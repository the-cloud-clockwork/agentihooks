"""Live checks that the record of what each session was told forgets a session that ended or left the registry and a sub
agent that finished, and gives it back to one that goes on, asked of the installed code over a registry of its own."""

import os
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

ENDED, RUNNING, GONE = "probe-ended", "probe-running", "probe-gone"


@contextmanager
def _own_record() -> Generator[Callable[[str], None]]:
    """A registry and a record in a folder of their own; yields what registers a session there."""
    from hooks.context import broadcast

    with (
        TemporaryDirectory() as folder,
        patch.object(broadcast, "_sessions_path", lambda: Path(folder) / "sessions.json"),
        patch.object(broadcast, "_delivery_state_path", lambda: Path(folder) / "told.json"),
        patch.object(broadcast, "INIT_PID", 0),
        patch("hooks.context.project_sessions.record_session"),
    ):
        yield lambda session_id: broadcast.register_session(
            session_id, pid=os.getpid(), cwd=folder, model="", supersede=False
        )


def _holders() -> dict[str, dict[str, Any]]:
    from hooks.context import broadcast

    return broadcast._load_delivery_state()  # pyright: ignore[reportPrivateUsage]


def forgets() -> bool:
    """Whether the end of a session takes its record out of the file a tool call reads and drops a session long gone from
    the registry, while a running session keeps its record and a resumed one has it back."""
    from hooks.context import broadcast

    now = time.time()
    told = {"brain/probe": {"hash": "probe", "ts": now}}
    old = {"brain/probe": {"hash": "probe", "ts": now - broadcast.SESSION_MAX_AGE_SECONDS - 60}}

    with _own_record() as start:
        start(ENDED)
        start(RUNNING)
        broadcast._save_delivery_state({ENDED: told, RUNNING: told, GONE: old})  # pyright: ignore[reportPrivateUsage]
        broadcast.mark_session_closed(ENDED, os.getpid())
        broadcast.heartbeat_sessions()
        ended = _holders() == {RUNNING: told}
        start(ENDED)
        resumed = _holders() == {RUNNING: told, ENDED: told}
    return ended and resumed


def forgets_sub_agent() -> bool:
    """Whether the stop of a sub agent takes its record out of the file a tool call reads while its session runs, and one
    that starts again or goes on after a held stop has it back."""
    from hooks.context import broadcast

    told = {"brain/probe": {"hash": "probe", "ts": time.time()}}
    both = {RUNNING: told, ENDED: told}
    seen: list[bool] = []
    with _own_record() as start:
        start(RUNNING)
        start(ENDED)
        broadcast._save_delivery_state(both)  # pyright: ignore[reportPrivateUsage]
        for go_on in (start, broadcast._reopen_sub_agent):  # pyright: ignore[reportPrivateUsage]
            broadcast.end_sub_agent({"session_id": RUNNING, "agent_id": ENDED})
            seen.append(_holders() == {RUNNING: told})
            go_on(ENDED)
            seen.append(_holders() == both)
    return all(seen)
