"""The processes of one canary play, found by what only that play has: its sandbox and the process session it started."""

from __future__ import annotations

import contextlib
import os
import signal
import time
from pathlib import Path

from hooks import proc
from scripts.terminate_agent import agent_environ

GRACE_S = 5.0
POLL_S = 0.05


class Play:
    """A process is of the play when its environment names the sandbox, when it stands in the process session the
    runner started, or when it descends from such a process. One seen once stays known after its parent is gone."""

    def __init__(self, state: Path, home: Path) -> None:
        self._state, self._home = str(state), str(home)
        self._leader: proc.Process | None = None
        self._known: set[tuple[int, int]] = set()

    def look(self, pid: int) -> None:
        """Note the process the runner started and every process of the play that runs now."""
        self._leader = self._leader or proc.find(pid)
        self._members()

    def _own(self, process: proc.Process, table: dict[int, proc.Process]) -> bool:
        if (process.pid, process.start_time) in self._known:
            return True
        leader = self._leader
        if leader is not None and process.sid == leader.pid:
            return leader.pid not in table or table[leader.pid].start_time == leader.start_time
        state, home = agent_environ(process.pid, ("AGENTIHOOKS_HOME", "HOME"))
        return state == self._state or home == self._home

    def _members(self) -> list[proc.Process]:
        table = proc.processes()
        found = {pid for pid, process in table.items() if self._own(process, table)}
        while more := {pid for pid, process in table.items() if process.ppid in found} - found:
            found |= more
        members = [table[pid] for pid in sorted(found - {os.getpid()})]
        self._known.update((process.pid, process.start_time) for process in members)
        return [process for process in members if process.state != proc.ZOMBIE]

    def _signalled(self, number: signal.Signals) -> list[proc.Process]:
        """Send the signal once to each process of the play; those that still run after the grace."""
        told: set[tuple[int, int]] = set()
        deadline = time.monotonic() + GRACE_S
        while (left := self._members()) and time.monotonic() < deadline:
            for process in left:
                if (process.pid, process.start_time) not in told:
                    _send(process, number)
                    told.add((process.pid, process.start_time))
            time.sleep(POLL_S)
        return left

    def end(self) -> list[int]:
        """End every process of the play; the numbers of those that outlive SIGKILL."""
        if not self._signalled(signal.SIGTERM):
            return []
        return [process.pid for process in self._signalled(signal.SIGKILL)]


def _send(process: proc.Process, number: signal.Signals) -> None:
    with contextlib.suppress(OSError):
        handle = os.pidfd_open(process.pid)
        try:
            if proc.start_time(process.pid) == process.start_time:
                signal.pidfd_send_signal(handle, number)
        finally:
            os.close(handle)
