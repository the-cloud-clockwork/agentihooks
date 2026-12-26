"""Live check that the idle loop of the installed Serena router outlives an error: its first wait fails, and the round
still releases an idle backend. The router's packages load in a child on the interpreter the router runs on."""

import asyncio
import logging
import subprocess
import sys
from io import StringIO
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
ERROR = "the probe's late import"


async def released() -> bool:
    """Whether the loop logs the failed wait with its traceback, releases the idle backend and waits again."""
    from hooks.serena_router import app
    from hooks.serena_router.pool import Backend, BackendConfig, Pool

    config = BackendConfig(command=("serena",))
    pool = cast(Any, Pool(config))
    pool._backends[ROOT] = Backend(ROOT, config)
    again = asyncio.Event()
    waits = iter((ModuleNotFoundError(ERROR),))

    async def wait(_delay: float) -> None:
        if error := next(waits, None):
            raise error
        again.set()
        await asyncio.Event().wait()

    log = StringIO()
    handler = logging.StreamHandler(log)
    logger = logging.getLogger(app.__name__)
    logger.addHandler(handler)
    try:
        with patch.object(app, "scheduled_wait", wait), patch.object(app, "EVICT_EVERY_SECONDS", 0):
            loop = asyncio.create_task(cast(Any, app)._evict_forever(pool))
            second = asyncio.create_task(again.wait())
            await asyncio.wait((loop, second), timeout=SECONDS / 2, return_when=asyncio.FIRST_COMPLETED)
            alive = again.is_set() and not loop.done()
            loop.cancel()
            second.cancel()
            await asyncio.gather(loop, second, return_exceptions=True)
    finally:
        logger.removeHandler(handler)
    return alive and not pool.snapshot() and f"ModuleNotFoundError: {ERROR}" in log.getvalue()


def survives() -> bool:
    command = [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.serena_idle_loop"]
    try:
        child = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return child.returncode == 0


if __name__ == "__main__":
    raise SystemExit(not asyncio.run(released()))
