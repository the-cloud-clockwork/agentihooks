"""Live check that nothing of ours stops a login renewal while it runs, asked of the installed code over a login folder
of its own and a stand in keeper pass. It reads no login, starts no renewal and stops no process."""

import signal
import threading
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

RENEWAL_S = 0.3


def _outlasts(wait: Callable[[], object], ends: Callable[[], object]) -> bool:
    """Whether ``wait`` returns only after a renewal that ends by ``ends``."""
    ended = threading.Event()

    def end() -> None:
        ended.set()
        ends()

    renewal = threading.Timer(RENEWAL_S, end)
    renewal.start()
    wait()
    kept = ended.is_set()
    renewal.join()
    return kept


def _stop_waits() -> bool:
    from scripts.hive import master_login_recovery

    stored, handlers = threading.Event(), dict[int, Callable[[int, None], None]]()
    renewal = threading.Timer(RENEWAL_S, stored.set)
    with (
        patch.object(signal, "signal", handlers.__setitem__),
        patch.object(master_login_recovery, "_passes", [renewal]),
    ):
        master_login_recovery.outlive_stop()
        renewal.start()
        held = master_login_recovery.running(renewal, monotonic())
        try:
            handlers[signal.SIGTERM](signal.SIGTERM, None)
        except (KeyError, SystemExit):
            kept = stored.is_set()
        else:
            kept = False
    renewal.join()
    return held and kept


def kept() -> bool:
    """Whether the end of a session, a stop of the hive service and its restart on new code each wait for a renewal."""
    from scripts import master_claude_login as login
    from scripts.hive import daemon

    with TemporaryDirectory() as folder, patch.object(login.hooks_config, "AGENTIHOOKS_HOME", Path(folder)):
        lock = login.home(1) / login.REFRESH_LOCK
        lock.mkdir(parents=True)
        session_waits = _outlasts(login.await_renewal, lock.rmdir)
    return session_waits and _stop_waits() and "KillMode=process\n" in daemon.unit("/bin/agentihooks")
