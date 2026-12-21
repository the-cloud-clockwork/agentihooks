"""A quick engineer's saved local command: its literal argument list, how it is checked and how its seat runs it."""

import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard

from hooks import proc, secrets
from scripts.quick.guard import QuickError
from scripts.quick.registry import Seat
from scripts.swarm_v2.supervision_processes import subreaper

NATIVE = ("claude", "codex")
PROGRAM = "program"
PROMPT_ENV = "AGENTIHOOKS_QUICK_PROMPT_FILE"
WRAPPED_ENV = "AGENTIHOOKS_QUICK_WRAPPED"
STOP_GRACE_S = 3.0
STOP_POLL_S = 0.1
REAP_ROUNDS = 100
LAUNCHER = "command.sh"
PID = "command.pid"
SEEN = "command.seen"
PANE = "command.pane"
OVERRIDE = "--engineer-command needs N=<JSON list> with N from 1 to {engineers}"


@dataclass(frozen=True)
class _Pane:
    path: Path
    leader: tuple[int, int]
    session: tuple[int, int]
    runner: tuple[int, int]
    protected: frozenset[tuple[int, int]]
    known: set[tuple[int, int]]


def _argument_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def parse(text: str) -> tuple[str, ...]:
    """The literal argument list a JSON array of non empty strings names."""
    try:
        value: object = json.loads(text)
    except ValueError as error:
        raise QuickError("a command must be a JSON list of arguments") from error
    items = value if _argument_list(value) else []
    argv = tuple(item for item in items if isinstance(item, str) and item)
    if not argv or len(argv) != len(items):
        raise QuickError("a command must be a non empty JSON list of non empty strings")
    if any("\0" in item or "\n" in item for item in argv):
        raise QuickError("a command argument may not hold a NUL or a newline")
    return argv


def _override(text: str, engineers: int) -> tuple[int, tuple[str, ...]]:
    number, sign, argv = text.partition("=")
    if not sign or not number.isdigit() or not 1 <= int(number) <= engineers:
        raise QuickError(OVERRIDE.format(engineers=engineers))
    return int(number), parse(argv)


def _found(executable: str, environ: Mapping[str, str]) -> str | None:
    directory = Path(environ.get("PWD", os.getcwd()))
    if "/" in executable:
        candidate = directory / executable
        return str(candidate.absolute()) if candidate.is_file() and os.access(candidate, os.X_OK) else None
    search = os.pathsep.join(str(directory / entry) for entry in environ.get("PATH", os.defpath).split(os.pathsep))
    return shutil.which(executable, path=search)


def _check(argv: tuple[str, ...], environ: Mapping[str, str]) -> tuple[str, ...]:
    if any(secrets.scan(item) for item in argv):
        raise QuickError("a command argument looks like a credential; let the program read it from its own environment")
    executable = _found(argv[0], environ)
    if executable is None:
        raise QuickError(f"command program {Path(argv[0]).name} was not found or cannot be run")
    return (executable, *argv[1:])


def recipes(
    common: str, overrides: Sequence[str], harnesses: Sequence[str], environ: Mapping[str, str]
) -> list[tuple[str, ...]]:
    """Each engineer's checked command: the common one, replaced per engineer by an ``N=<JSON list>`` override."""
    commands = [parse(common) if common else ()] * len(harnesses)
    for text in overrides:
        number, argv = _override(text, len(harnesses))
        commands[number - 1] = argv
    for index, argv in enumerate(commands):
        if harnesses[index] == PROGRAM and not argv:
            raise QuickError("a program engineer needs a command")
        if argv:
            commands[index] = _check(argv, environ)
    return commands


def kind(seat: Seat) -> str:
    """native without a command, wrapper for a Claude or Codex command, program for an ordinary local program."""
    if not seat.command:
        return "native"
    return "wrapper" if seat.harness in NATIVE else PROGRAM


def capabilities(seat: Seat) -> dict[str, bool]:
    """The lifecycle the seat supports: agent hooks, automatic handoff and prompts typed by the tick."""
    agent = kind(seat) != PROGRAM
    return {"agent_hooks": agent, "automatic_handoff": agent, "prompt_typing": agent}


def identity(seat: Seat) -> dict[str, str | int]:
    """The seat's safe command identity: its kind, the program's file name and how many arguments follow it."""
    if not seat.command:
        return {"kind": "native", "program": seat.harness, "arguments": 0}
    return {"kind": kind(seat), "program": Path(seat.command[0]).name, "arguments": len(seat.command) - 1}


def auth(seat: Seat) -> tuple[str, str]:
    """The authentication and account the seat runs with: default for a program, which reads no agent login."""
    return ("default", "") if kind(seat) == PROGRAM else (seat.auth, seat.account)


def script(argv: Sequence[str], exports: Mapping[str, str], pid_file: Path, directory: str) -> str:
    name = run_program.__name__
    runner = (
        "import os; environ = dict(os.environ); from pathlib import Path; import sys; "
        f"from {run_program.__module__} import {name}, proc; "
        f"sys.exit({name}(Path(sys.argv[1]), sys.argv[2:], environ, tuple(proc.processes().values())))"
    )
    lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        *(f"export {name}={shlex.quote(value)}" for name, value in sorted(exports.items())),
        f"if cd -- {shlex.quote(directory)}; then",
        f"    {shlex.join([sys.executable, '-I', '-c', runner, str(pid_file), *argv])} || true",
        "fi",
        "unset AGENTIHOOKS_PROFILE_REPORT",
        "unset AGENTIHOOKS_PROFILE",
        "exec /bin/bash -l",
    ]
    return "\n".join(lines) + "\n"


def forget(seat_dir: Path) -> None:
    """Drop the process the seat's previous launcher recorded, before a new one starts."""
    for name in (PID, SEEN, PANE):
        (seat_dir / name).unlink(missing_ok=True)


def alive(seat_dir: Path, proc_root: Path = Path("/proc")) -> bool:
    try:
        pid = int((seat_dir / PID).read_text().strip())
        seen = (seat_dir / SEEN).read_text()
    except (OSError, ValueError):
        return False
    found = proc.processes(proc_root).get(pid)
    return found is not None and found.state not in ("Z", "X") and seen == f"{pid} {found.start_time}"


def record(pid_file: Path, pid: int) -> int:
    process = proc.processes(Path("/proc"))[pid]
    pid_file.with_name(SEEN).write_text(f"{pid} {process.start_time}")
    pid_file.write_text(str(pid))
    return process.start_time


def _write_pane(pane: _Pane) -> None:
    protected = (pane.leader, pane.session, pane.runner, *sorted(pane.protected))
    before = "\n".join(f"{pid} {start}" for pid, start in protected)
    known = "\n".join(f"{pid} {start}" for pid, start in sorted(pane.known))
    pending = pane.path.with_name(PANE + ".pending")
    pending.write_text(before + "\n\n" + known)
    pending.replace(pane.path)


def _record_pane(pid_file: Path, pid: int, protected: Sequence[proc.Process]) -> _Pane:
    table = proc.processes(Path("/proc"))
    leader = table[pid]
    session = table[leader.sid]
    runner = table[leader.ppid]
    pane = _Pane(
        pid_file.with_name(PANE),
        (leader.pid, leader.start_time),
        (session.pid, session.start_time),
        (runner.pid, runner.start_time),
        frozenset((found.pid, found.start_time) for found in protected if found.sid == leader.sid),
        set(),
    )
    _write_pane(pane)
    return pane


def _pair(line: str) -> tuple[int, int]:
    pid, start = map(int, line.split())
    return pid, start


def _read_pane(seat_dir: Path) -> _Pane | None:
    try:
        text = (seat_dir / PANE).read_text()
    except FileNotFoundError:
        return None
    before, known = text.split("\n\n")
    leader, session, runner, *protected = [_pair(line) for line in before.splitlines()]
    if session not in protected or runner not in protected or leader in protected:
        raise ValueError
    return _Pane(
        seat_dir / PANE, leader, session, runner, frozenset(protected), {_pair(line) for line in known.splitlines()}
    )


def _owned_roots(pane: _Pane, table: Mapping[int, proc.Process]) -> set[int]:
    return {
        pid
        for pid, start in pane.known | {pane.leader}
        if (found := table.get(pid)) is not None
        and found.start_time == start
        and found.sid == pane.session[0]
        and (pid, start) not in pane.protected
    }


def _pane_descendants(pane: _Pane, table: Mapping[int, proc.Process]) -> list[proc.Process]:
    children: dict[int, list[proc.Process]] = {}
    for found in table.values():
        children.setdefault(found.ppid, []).append(found)
    owned = _owned_roots(pane, table)
    pending = deque(owned)
    if pane.runner[0] in table:
        pending.append(pane.runner[0])
    visited = set(pending)
    for _ in table:
        if not pending:
            break
        for found in children.get(pending.popleft(), ()):
            if found.pid not in visited and (found.pid, found.start_time) not in pane.protected:
                visited.add(found.pid)
                if found.sid == pane.session[0]:
                    owned.add(found.pid)
                pending.append(found.pid)
    return [found for found in table.values() if found.pid in owned and found.state not in ("Z", "X")]


def _refresh_pane(pane: _Pane) -> None:
    current = _read_pane(pane.path.parent)
    if current is None or (current.leader, current.session, current.runner, current.protected) != (
        pane.leader,
        pane.session,
        pane.runner,
        pane.protected,
    ):
        raise ValueError
    pane.known.update(current.known)


def _pane_members(pane: _Pane) -> list[proc.Process]:
    table = proc.processes(Path("/proc"))
    _refresh_pane(pane)
    for pid, start in (pane.leader, pane.session, pane.runner):
        found = table.get(pid)
        if found is not None and found.start_time != start:
            raise ValueError
    members = _pane_descendants(pane, table)
    pane.known.update((found.pid, found.start_time) for found in members)
    return members


def _signal_pane(pane: _Pane, number: signal.Signals) -> None:
    for member in _pane_members(pane):
        with contextlib.suppress(ProcessLookupError):
            descriptor = os.pidfd_open(member.pid)
            try:
                found = proc.processes(Path("/proc")).get(member.pid)
                if found is not None and found.start_time == member.start_time and found.sid == pane.session[0]:
                    signal.pidfd_send_signal(descriptor, number)
            finally:
                os.close(descriptor)


def _end_pane(pane: _Pane) -> bool:
    return _ended(lambda: [found.pid for found in _pane_members(pane)], lambda number: _signal_pane(pane, number))


def _hand_terminal(group: int) -> None:
    previous = signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    try:
        with contextlib.suppress(OSError):
            os.tcsetpgrp(0, group)
    finally:
        signal.signal(signal.SIGTTOU, previous)


def _members(group: int, start: int) -> list[int]:
    table = proc.processes(Path("/proc"))
    leader = table.get(group)
    if leader is not None and leader.start_time != start:
        return []
    return [found.pid for found in table.values() if found.pgid == group and found.state not in ("Z", "X")]


def _ended(members: Callable[[], list[int]], send: Callable[[signal.Signals], None]) -> bool:
    for number in (signal.SIGTERM, signal.SIGKILL):
        if members():
            with contextlib.suppress(ProcessLookupError):
                send(number)
        deadline = time.monotonic() + STOP_GRACE_S
        while members() and time.monotonic() < deadline:
            time.sleep(STOP_POLL_S)
        if not members():
            return True
    return False


def _end_group(group: int, start: int) -> bool:
    return _ended(lambda: _members(group, start), lambda number: os.killpg(group, number))  # NOSONAR


def run_program(
    pid_file: Path,
    argv: list[str],
    environ: Mapping[str, str],
    protected: Sequence[proc.Process] = (),
) -> int:
    """Run the program with the captured launcher environment and clean its owned pane before reaping it."""
    terminal = os.isatty(0)
    pid_file.with_name(PANE).unlink(missing_ok=True)
    if protected:
        subreaper()
    with subprocess.Popen(argv, env=environ, process_group=0) as process:
        pane = _record_pane(pid_file, process.pid, protected) if protected else None
        start = record(pid_file, process.pid)
        try:
            if terminal:
                _hand_terminal(process.pid)
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGCONT)  # NOSONAR
            if protected:
                while (exited := os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOWAIT)) is not None:
                    if exited.si_pid == process.pid:
                        break
                    os.waitpid(exited.si_pid, 0)
            else:
                os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
            for _ in range(REAP_ROUNDS):
                if _end_pane(pane) if pane is not None else _end_group(process.pid, start):
                    break
            if pane is not None:
                _write_pane(pane)
            return process.wait()
        finally:
            if terminal:
                _hand_terminal(os.getpgrp())


def _stop_pane(pane: _Pane, pid: int, seen: str, leader: proc.Process | None) -> bool:
    if pane.leader[0] != pid or seen != f"{pane.leader[0]} {pane.leader[1]}":
        return False
    if leader is not None and leader.sid != pane.session[0]:
        return False
    try:
        return not _pane_members(pane) if leader is None else _end_pane(pane)
    except (OSError, ValueError):
        return False


def stop(seat_dir: Path) -> bool:
    """End the verified program's owned pane descendants before allowing a replacement."""
    try:
        pid = int((seat_dir / PID).read_text())
        seen = (seat_dir / SEEN).read_text()
        pane = _read_pane(seat_dir)
    except (OSError, ValueError):
        return False
    table = proc.processes(Path("/proc"))
    leader = table.get(pid)
    if leader is not None and seen != f"{pid} {leader.start_time}":
        return False
    if pane is not None:
        return _stop_pane(pane, pid, seen, leader)
    if leader is None:
        return not any(found.pgid == pid and found.state not in ("Z", "X") for found in table.values())
    if leader.pgid == pid:
        return _end_group(pid, leader.start_time)
    try:
        descriptor = os.pidfd_open(pid)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    try:
        return _ended(
            lambda: [pid] if alive(seat_dir) else [], lambda number: signal.pidfd_send_signal(descriptor, number)
        )
    finally:
        os.close(descriptor)


def execute_native(
    harness: str,
    command: list[str],
    environ: Mapping[str, str],
    *,
    execvpe: Callable[[str, list[str], Mapping[str, str]], object] = os.execvpe,
) -> None:
    from scripts.quick import member, paths
    from scripts.routing import launch_override

    override = launch_override.command(harness, environ)
    child = dict(environ)
    if override:
        command = launch_override.wrap(override, command, environ)
        execvpe(command[0], command, child)
        return
    found = None if WRAPPED_ENV in environ else member.find(environ)
    if found is not None and found.seat.harness == harness and kind(found.seat) == "wrapper":
        command = [*found.seat.command, *command[1:]]
        child[PROMPT_ENV] = str(paths.opening(found.folder, found.seat.seat))
        child[WRAPPED_ENV] = found.seat.seat
    execvpe(command[0], command, child)
