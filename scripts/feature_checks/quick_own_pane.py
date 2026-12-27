"""Live check that a forced restart of a quick seat ends only the session in the seat's own pane, asked of the installed
restart and terminate command over sessions held in memory, with no pane, agent or session of this computer touched."""

import contextlib
import io
import itertools
import os
import subprocess
import sys
from collections.abc import Generator
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from hooks.proc import Process
from scripts import herdr_host, launch_admission, terminate_agent
from scripts.quick import launch, paths, registry
from scripts.quick.layout import MASTER
from scripts.quick.member import SEAT_ENV

SEAT, NAME, SOCKET, ELSEWHERE = "eng-1", "probe-writer", "probe.sock", "probe:p9"
PANES = {MASTER: "probe:p1", SEAT: "probe:p2"}


class Computer:
    """A crew of two seats and the live sessions of its computer, each in a pane of a herdr server."""

    def __init__(self, home: str) -> None:
        self.environ = {"HOME": home, "AGENTIHOOKS_HOME": home}
        self.folder = Path(home) / "crew"
        self.live: dict[int, tuple[terminate_agent.Session, str, str]] = {}
        self.pids = itertools.count(4000)
        self.starts = 0
        seats = (
            registry.Seat(1, MASTER, PANES[MASTER], "claude", "probe-lead", "first-lead"),
            registry.Seat(2, SEAT, PANES[SEAT], "claude", NAME, "first-writer"),
        )
        registry.save(self.folder, registry.Swarm("quick-probe", home, seats))
        paths.create(self.folder, list(PANES))

    def runs(self, name: str, session_id: str, pane: str, socket: str = SOCKET) -> None:
        pid = next(self.pids)
        process = Process(pid, 1, pid, pid, 1, "S", "claude", ("claude",))
        self.live[pid] = (terminate_agent.Session(session_id, "claude", name, process, "", "alive"), pane, socket)

    def sessions(self) -> list[terminate_agent.Session]:
        return [session for session, _, _ in self.live.values()]

    def ids(self) -> set[str]:
        return {session.session_id for session in self.sessions()}

    def variables(self, pid: int, keys: tuple[str, ...], *proc: Path) -> tuple[str, ...]:
        _, pane, socket = self.live[pid]
        known = {"HERDR_PANE_ID": pane, "HERDR_SOCKET_PATH": socket}
        return tuple(known.get(key, "") for key in keys)

    def members(
        self, session: terminate_agent.Session, items: list[terminate_agent.Session], force_shared: bool = False
    ) -> list[Process]:
        return [session.process]

    def ended(self, session: terminate_agent.Session, members: list[Process], timeout: float) -> bool:
        del self.live[session.process.pid]
        return False

    def run(
        self, command: list[str], *, capture_output: bool, check: bool, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        out, err = (io.StringIO(), io.StringIO()) if capture_output else (sys.stdout, sys.stderr)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return subprocess.CompletedProcess(command, terminate_agent.main(command[3:]))

    def bare(self, pane_id: str) -> bool:
        return (pane_id, SOCKET) not in {(pane, socket) for _, pane, socket in self.live.values()}

    def start(self, arguments: list[str], environ: dict[str, str]) -> int:
        self.starts += 1
        name, pane = (arguments[arguments.index(option) + 1] for option in ("--name", "--pane"))
        session_id = f"successor-{self.starts}"
        self.runs(name, session_id, pane)
        return 0 if registry.bind(self.folder, environ[SEAT_ENV], pane, session_id) else 1

    def force(self, seat: str = SEAT) -> str:
        return launch.force(
            self.folder, seat, self.environ, bare=self.bare, start=self.start, sleep=lambda seconds: None
        )


@contextlib.contextmanager
def computer() -> Generator[Computer, None, None]:
    clock = itertools.count(0, 1000)
    with TemporaryDirectory() as home:
        found = Computer(home)
        processes = SimpleNamespace(run=found.run, TimeoutExpired=subprocess.TimeoutExpired)
        with (
            patch.dict(os.environ, {"HERDR_SOCKET_PATH": SOCKET}),
            patch.object(herdr_host, "rename_agent", return_value=True),
            patch.object(launch_admission, "check", return_value=True),
            patch.object(launch, "exited", return_value=[]),
            patch.object(launch, "time", SimpleNamespace(monotonic=lambda: next(clock))),
            patch.object(launch, "subprocess", processes),
            patch.object(terminate_agent, "sessions", found.sessions),
            patch.object(terminate_agent, "agent_environ", found.variables),
            patch.object(terminate_agent, "talked_to", return_value=""),
            patch.object(terminate_agent, "validate", found.members),
            patch.object(terminate_agent, "terminate", found.ended),
        ):
            yield found


def spared() -> bool:
    """Whether a forced restart leaves a session of the seat's name in another pane alive, starts the seat anew, and
    still replaces the live agent in the seat's own pane."""
    with computer() as found:
        found.runs(NAME, "by-hand", ELSEWHERE)
        anew = found.force() == "started" and found.ids() == {"by-hand", "successor-1"}
        return anew and found.force() == "started" and found.ids() == {"by-hand", "successor-2"}
