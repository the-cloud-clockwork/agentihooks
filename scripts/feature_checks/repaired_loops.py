"""Live check that two service loops outlive an error: the content watcher of the shared MCP server, and the caller loop
of a master's Google sign in holder. The server's packages load in a child on the interpreter the server runs on."""

import asyncio
import logging
import subprocess
import sys
import threading
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock, patch

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
WAIT_ERROR, RELOAD_ERROR, ACCEPT_ERROR = "the probe's wait", "the probe's reload", "the probe's accept"


async def watcher_outlives() -> bool:
    """Whether the watcher logs a failed wait and a failed reload, reloads in the next round and waits again."""
    from scripts.mcp_serving import watch

    again = asyncio.Event()
    waits, reloads = iter((RuntimeError(WAIT_ERROR), None)), iter((RuntimeError(RELOAD_ERROR), None))
    reloaded: list[bool] = []

    async def wait(_delay: float) -> None:
        for error in waits:
            if error:
                raise error
            return
        again.set()
        await asyncio.Event().wait()

    async def refresh(_mcp: object) -> bool:
        if error := next(reloads, None):
            raise error
        reloaded.append(True)
        return True

    log = StringIO()
    handler = logging.StreamHandler(log)
    logger = logging.getLogger(watch.__name__)
    logger.addHandler(handler)
    try:
        with (
            patch.object(watch, "scheduled_wait", wait),
            patch.object(watch, "refresh", refresh),
            patch.object(watch, "SECONDS", 0),
        ):
            loop = asyncio.create_task(cast(Any, watch)._watch(Mock()))
            third = asyncio.create_task(again.wait())
            await asyncio.wait((loop, third), timeout=SECONDS / 4, return_when=asyncio.FIRST_COMPLETED)
            alive = again.is_set() and not loop.done()
            loop.cancel()
            third.cancel()
            await asyncio.gather(loop, third, return_exceptions=True)
    finally:
        logger.removeHandler(handler)
    return alive and reloaded == [True] and WAIT_ERROR in log.getvalue() and RELOAD_ERROR in log.getvalue()


def holder_outlives() -> bool:
    """Whether the holder reports a caller it failed to take, answers the next one and ends once its server closed."""
    from scripts.hive import master_google

    caller, answered = object(), threading.Event()
    took = [OSError(24, ACCEPT_ERROR), (caller, None), OSError(9, "closed")]
    server = Mock(accept=Mock(side_effect=took), fileno=Mock(side_effect=[3, -1]))

    def answer(conn: object, _session: int) -> None:
        if conn is caller:
            answered.set()

    holder = cast(Any, master_google.Holder())
    said = StringIO()
    with (
        patch.object(holder, "answer", answer),
        patch.object(master_google, "ACCEPT_RETRY_S", 0),
        redirect_stderr(said),
    ):
        try:
            holder.serve(server, 1)
        except OSError:
            return False
        return answered.wait(SECONDS / 4) and ACCEPT_ERROR in said.getvalue()


def survives() -> bool:
    command = [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.repaired_loops"]
    try:
        child = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return child.returncode == 0


if __name__ == "__main__":
    raise SystemExit(not (holder_outlives() and asyncio.run(watcher_outlives())))
