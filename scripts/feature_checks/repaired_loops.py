"""Live check that the repaired service loops outlive an error: the content watcher of the shared MCP server, the caller
loop of a master's Google sign in holder, and the intervals nobody asks for their error, which are that holder's
renewal, the memory upload and the lab's metrics upload. The server's packages load in a child on the interpreter the
server runs on."""

import asyncio
import json
import logging
import subprocess
import sys
import threading
from contextlib import redirect_stderr, suppress
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
WAIT_ERROR, RELOAD_ERROR, ACCEPT_ERROR = "the probe's wait", "the probe's reload", "the probe's accept"
TURN_ERROR, TURN_S = "the probe's turn", 0.01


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
        TemporaryDirectory(prefix="holder-check-") as folder,
        patch.object(master_google, "log_path", lambda: Path(folder) / "holder.log"),
    ):
        try:
            holder.serve(server, 1)
        except OSError:
            return False
        log = Path(folder) / "holder.log"
        return (
            answered.wait(SECONDS / 4)
            and not said.getvalue()
            and log.is_file()
            and json.loads(log.read_text().splitlines()[-1])["error"] == "OSError"
        )


class _Turn:
    """A turn of an interval whose first call raises and whose later ones succeed."""

    def __init__(self) -> None:
        self.errors, self.again = [OSError(TURN_ERROR)], threading.Event()

    def __call__(self, *_: object) -> Mock:
        if self.errors:
            raise self.errors.pop()
        self.again.set()
        return Mock(error="")


def owners_outlive() -> bool:
    """Whether the memory upload, the lab's metrics upload and the renewal of a master's Google sign in each run again
    after a failed turn, and report its error by its type and never by its message."""
    from hooks.memory import spool
    from scripts import openbao_kv
    from scripts.ci_lab import memory_sink
    from scripts.hive import master_google
    from scripts.scheduler.process_interval import Interval

    turns = upload, post, renew = _Turn(), _Turn(), _Turn()
    sink, holder, said = memory_sink.MemorySink(Mock()), cast(Any, master_google.Holder()), StringIO()
    holder._bao = Mock()

    def note(text: str, *values: object) -> None:
        said.write(text % values if values else text)

    with (
        patch.object(spool, "log", note),
        patch.object(sink, "_post_waiting", post),
        patch.object(logging.getLogger(memory_sink.__name__), "error", note),
        patch.object(openbao_kv, "renew_self", renew),
        TemporaryDirectory(prefix="renewal-check-") as folder,
        patch.object(master_google, "log_path", lambda: Path(folder) / "holder.log"),
        redirect_stderr(said),
    ):
        intervals = [Interval(sink.flush, every=TURN_S), Interval(holder.renew, every=TURN_S)]
        for interval in intervals:
            interval.start()
        intervals.append(spool.start_flusher(Mock(flush=upload), Mock(), TURN_S))
        alive = all(turn.again.wait(SECONDS / 6) for turn in turns)
        for interval in intervals:
            with suppress(OSError):
                interval.close()
        log = Path(folder) / "holder.log"
        recorded = log.read_text() if log.is_file() else ""
    return (
        alive
        and said.getvalue().count(OSError.__name__) == len(turns) - 1
        and recorded.count(OSError.__name__) == 1
        and TURN_ERROR not in said.getvalue() + recorded
    )


def survives() -> bool:
    command = [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.repaired_loops"]
    try:
        child = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return child.returncode == 0


if __name__ == "__main__":
    raise SystemExit(not (holder_outlives() and owners_outlive() and asyncio.run(watcher_outlives())))
