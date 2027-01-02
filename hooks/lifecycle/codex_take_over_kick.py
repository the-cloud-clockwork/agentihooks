import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from hooks._async import fork_and_call
from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from hooks.lifecycle.guard import _home  # pyright: ignore[reportPrivateUsage]
from scripts import aicode_tokens, openbao_kv

STAMP = "codex-take-over.stamp"
INTERVAL_S = 15 * 60
TIMEOUT_S = 120


def turn() -> None:
    from scripts import codex_refresh

    codex_refresh.take_over()


def _due(stamp: Path) -> bool:
    try:
        return time.time() - stamp.stat().st_mtime >= INTERVAL_S
    except OSError:
        return True


def kick(home: Path | None = None, environ: Mapping[str, str] | None = None) -> bool:
    """Look in the background, at most every quarter of an hour, for a login another machine renewed."""
    environ = os.environ if environ is None else environ
    stamp = (home or _home()) / STAMP
    if sys.platform == "win32" or openbao_kv.from_env(environ) is None or not _due(stamp):
        return False
    try:
        if aicode_tokens.refresh_authority(environ):
            return False
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        fork_and_call(turn, timeout_sec=TIMEOUT_S, task_name="codex take over")
    except OSError as exc:
        log("codex take over failed to start", {"error": str(exc)})
        return False
    return True
