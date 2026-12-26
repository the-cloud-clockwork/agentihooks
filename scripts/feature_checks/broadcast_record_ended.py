"""Live check that the record of what each session was told forgets a session that ended or left the registry and gives it
back to a session that resumes, asked of the installed code over a registry and a record of its own."""

import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

ENDED, RUNNING, GONE = "probe-ended", "probe-running", "probe-gone"


def forgets() -> bool:
    """Whether the end of a session takes its record out of the file a tool call reads and drops a session long gone from
    the registry, while a running session keeps its record and a resumed one has it back."""
    from hooks.context import broadcast

    now, pid = time.time(), os.getpid()
    told = {"brain/probe": {"hash": "probe", "ts": now}}
    old = {"brain/probe": {"hash": "probe", "ts": now - broadcast.SESSION_MAX_AGE_SECONDS - 60}}

    with (
        TemporaryDirectory() as folder,
        patch.object(broadcast, "_sessions_path", lambda: Path(folder) / "sessions.json"),
        patch.object(broadcast, "_delivery_state_path", lambda: Path(folder) / "told.json"),
        patch.object(broadcast, "INIT_PID", 0),
        patch("hooks.context.project_sessions.record_session"),
    ):

        def start(session_id: str) -> None:
            broadcast.register_session(session_id, pid=pid, cwd=folder, model="", supersede=False)

        def holders() -> dict[str, dict[str, Any]]:
            return broadcast._load_delivery_state()  # pyright: ignore[reportPrivateUsage]

        start(ENDED)
        start(RUNNING)
        broadcast._save_delivery_state({ENDED: told, RUNNING: told, GONE: old})  # pyright: ignore[reportPrivateUsage]
        broadcast.mark_session_closed(ENDED, pid)
        broadcast.heartbeat_sessions()
        ended = holders() == {RUNNING: told}
        start(ENDED)
        resumed = holders() == {RUNNING: told, ENDED: told}
    return ended and resumed
