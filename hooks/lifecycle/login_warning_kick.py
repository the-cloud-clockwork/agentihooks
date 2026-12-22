import os
import sys
import time
from pathlib import Path

from hooks import config
from hooks._async import fork_and_call
from hooks.common import log  # pyright: ignore[reportUnknownVariableType]

STAMP = "login-warning.stamp"
DAY_S = 24 * 3600
TIMEOUT_S = 120
SEATS = ("master@", "master-", "slave@", "slave-")


def _due(stamp: Path) -> bool:
    try:
        return time.time() - stamp.stat().st_mtime >= DAY_S
    except OSError:
        return True


def kick(start: bool) -> bool:
    """Read the end dates of the stored master logins in the background at each start of a master or its slave, and at
    one stop a day."""
    name = os.environ.get("AGENTIHOOKS_AGENT_NAME", "")
    if sys.platform == "win32" or not os.environ.get("AGENTIHOOKS_SWARM") or not name.startswith(SEATS):
        return False
    try:
        stamp = Path(config.AGENTIHOOKS_HOME) / STAMP
        if not (start or _due(stamp)):
            return False
        from scripts.routing.login_expiry import warn_ahead

        stamp.touch()
        fork_and_call(warn_ahead, timeout_sec=TIMEOUT_S, task_name="master login warning")
    except (ImportError, OSError) as exc:
        log("master login warning failed to start", {"error": str(exc)})
        return False
    return True


def stop() -> None:
    """Keep the recovery copy of the login this session runs on, then start the daily check."""
    from scripts import master_claude_login

    master_claude_login.checkpoint(os.environ)
    kick(start=False)
