"""The process table the threads of the hive service share, so the lanes, the heartbeat and the presence step of a round
walk ``/proc`` once. Only ``hive run`` shares it: every other process, a launch too, walks it at each read. What admission
decides on, the published headroom, an offer at hand and a launch, is walked anew and serves the others from then on."""

import math
import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Lock

from hooks.context import account_sessions

AGE_S = 5.0
Processes = dict[str, dict[int, str]]


class ProcessTable:
    def __init__(self) -> None:
        self.clock = time.monotonic
        self.serving = False
        self._anew: ContextVar[bool] = ContextVar("process_table_anew", default=False)
        self._lock = Lock()
        self._at = -math.inf
        self._found: Processes = {}

    @contextmanager
    def serve(self) -> Generator[None]:
        """Share one table between the threads of this process until the block ends."""
        self.serving = True
        try:
            yield
        finally:
            self.serving = False
            self._at = -math.inf

    @contextmanager
    def anew(self) -> Generator[None]:
        """Walk the table at every read this thread makes inside."""
        token = self._anew.set(True)
        try:
            yield
        finally:
            self._anew.reset(token)

    def read(self) -> Processes:
        """The agent processes by harness, at most AGE_S old while shared. A process that ended and a session that handed
        off its work leave at once, whatever the age of the table."""
        if not self.serving:
            return account_sessions.local_processes()
        with self._lock:
            now = self.clock()
            if self._anew.get() or now - self._at > AGE_S:
                self._found, self._at = account_sessions.local_processes(), now
            found = self._found
        left = {"claude": account_sessions.handed_off_pids()}
        return {
            harness: {
                pid: account
                for pid, account in pids.items()
                if pid not in left.get(harness, ()) and Path(f"/proc/{pid}").exists()
            }
            for harness, pids in found.items()
        }


TABLE = ProcessTable()
