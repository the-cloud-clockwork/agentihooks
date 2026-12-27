"""Close the old terminal after a quota handoff.

Once a session has handed its work to a new one, its next stop terminates it: a
herdr pane is closed by terminate-agent, a native tab by the launcher's closing
marker. AGENTIHOOKS_HANDOFF_CLOSE_OLD=0 keeps the old terminal open.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from hooks.context import master_coding
from hooks.lifecycle.guard import _home
from hooks.lifecycle.refresh import _closing_marker
from scripts.quick import grace, registry
from scripts.quick.layout import MASTER
from scripts.quick.member import Member, master_folder
from scripts.quick.member import find as find_member
from scripts.quick.registry import PENDING

CLOSE_ENV = "AGENTIHOOKS_HANDOFF_CLOSE_OLD"
CLAIM_HOLD_S = 180
RELAUNCH_S = 3600
HOLD_POLL_S = 5.0
HOLD_LIMIT_S = 7 * 24 * 3600


def due(payload: dict, environ: dict, status: str) -> bool:
    if payload.get("agent_id") or payload.get("stop_hook_active"):
        return False
    return environ.get(CLOSE_ENV, "1") != "0" and status == "handed_off"


def handoff_record(pid: int, session_id: str) -> Path:
    return _home() / f"handed-off-{pid}-{session_id}"


def close_command(pid: int, keep_pane: bool = False) -> list[str]:
    exe = shutil.which("agentihooks") or "agentihooks"
    return [
        exe,
        "terminate-agent",
        str(pid),
        "--type",
        "any",
        "--force-shared",
        *(["--keep-pane"] if keep_pane else []),
    ]


def quick_pending(environ: Mapping[str, str]) -> Member | None:
    """This session's quick seat when it handed off and still occupies the seat's pane."""
    found = find_member(environ)
    if found is None or found.seat.state != PENDING or found.seat.pane_id != environ.get("HERDR_PANE_ID"):
        return None
    return None if found.seat.seat == MASTER and grace.withdrawn(found.folder) else found


def relaunch_command(found: Member) -> list[str]:
    exe = str(Path(sys.executable).with_name("agentihooks"))
    return [exe, "quick", "relaunch", found.seat.seat, "--folder", str(found.folder), "--keep-trying"]


def _ran(argv: list[str], timeout: int, step: str) -> bool:
    from hooks.common import log  # pyright: ignore[reportUnknownVariableType]

    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        code, output = "timeout", (exc.stdout or b"") + (exc.stderr or b"")
    except OSError as exc:
        code, output = "unrunnable", str(exc).encode()
    else:
        if done.returncode == 0:
            return True
        code, output = done.returncode, (done.stdout or b"") + (done.stderr or b"")
    tail = output.decode(errors="replace")[-2000:]
    log(f"handoff close: {step} failed", {"argv": argv, "returncode": code, "output": tail})  # pyright: ignore[reportUnknownVariableType]
    return False


def close_and_relaunch(close_argv: list[str], relaunch_argv: list[str], claim: Path) -> None:
    """End the handed-off quick agent with its pane kept, then start its successor in that pane."""
    if not _ran(close_argv, 120, "terminate"):
        claim.unlink(missing_ok=True)
        return
    _ran(relaunch_argv, RELAUNCH_S, "relaunch")


def _outlast(held: Callable[[], bool], pid: int, claim: Path) -> bool:
    """Wait while the operator talks to the live master, as ``held`` tells; whether it still runs."""
    while (alive := Path(f"/proc/{pid}").exists()) and held():
        claim.touch()
        time.sleep(HOLD_POLL_S)
    return alive


def close_master(close_argv: list[str], relaunch_argv: list[str], claim: Path, folder: Path, pid: int) -> None:
    """``close_and_relaunch`` for a quick master once the operator lets it go, or its successor alone when it has died
    meanwhile; nothing when its handoff was taken back, by his keep going too."""
    alive = _outlast(partial(grace.held, folder), pid, claim)
    swarm = registry.load(folder)
    seat = swarm.seat(MASTER) if swarm else None
    if seat is None or seat.state != PENDING or (alive and grace.withdrawn(folder)):
        claim.unlink(missing_ok=True)
    elif alive:
        close_and_relaunch(close_argv, relaunch_argv, claim)
    else:
        _ran(relaunch_argv, RELAUNCH_S, "relaunch")


def close(command: list[str], marker: Path, record: Path, claim: Path) -> None:
    marker.touch()
    if _ran(command, 120, "terminate"):
        record.unlink(missing_ok=True)
    else:
        claim.unlink(missing_ok=True)


def close_held(command: list[str], marker: Path, record: Path, claim: Path, held: Callable[[], bool], pid: int) -> None:
    """``close`` for a master whose session moved to another account, once the operator lets it go."""
    _outlast(held, pid, claim)
    close(command, marker, record, claim)


def _hold(session_id: str, environ: Mapping[str, str]) -> Callable[[], bool] | None:
    """What tells whether the operator still talks to this session's master; None for a session that is no master."""
    if folder := master_folder(environ):
        return partial(grace.held, Path(folder))
    if not master_coding.is_master(session_id):
        return None
    slug, name = master_coding.bound(session_id, environ)
    return partial(_talks, slug, name) if slug and name else None


def _talks(slug: str, name: str) -> bool:
    from scripts.swarm import operator_grace

    return operator_grace.talks(slug, name)


def _claim(pid: int, session_id: str) -> Path:
    return _home() / f"handoff-close-{pid}-{session_id}.claim"


def _claimed(pid: int, session_id: str) -> bool:
    claim = _claim(pid, session_id)
    try:
        os.close(os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        try:
            if time.time() - claim.stat().st_mtime < CLAIM_HOLD_S:
                return False
            os.utime(claim)
        except FileNotFoundError:
            return False
    return True


def on_stop(payload: dict[str, Any]) -> bool:
    from hooks._async import fork_and_call
    from hooks.context.account_sessions import agent_pid
    from hooks.context.broadcast import _load_sessions

    session_id = str(payload.get("session_id", ""))
    pid = agent_pid()
    nested = bool(payload.get("agent_id") or payload.get("stop_hook_active"))
    quick = quick_pending(os.environ) if session_id and not nested else None
    recorded = session_id and handoff_record(pid, session_id).exists()
    status = "handed_off" if recorded else _load_sessions().get(session_id, {}).get("status")
    if quick is None and (not session_id or not due(payload, dict(os.environ), status)):
        return False
    if not _claimed(pid, session_id):
        return False
    claim = _claim(pid, session_id)
    if quick is not None:
        commands = (close_command(pid, keep_pane=True), relaunch_command(quick), claim)
        if quick.seat.seat == MASTER:
            held = (close_master, *commands, quick.folder, pid)
            fork_and_call(*held, timeout_sec=HOLD_LIMIT_S, task_name="quick-master-handoff-close")
        else:
            job = (close_and_relaunch, *commands)
            fork_and_call(*job, timeout_sec=RELAUNCH_S + 180, task_name="quick-handoff-close")
        return True
    ending = (close_command(pid), _closing_marker(pid, dict(os.environ)), handoff_record(pid, session_id), claim)
    if hold := _hold(session_id, os.environ):
        held = (close_held, *ending, hold, pid)
        fork_and_call(*held, timeout_sec=HOLD_LIMIT_S, task_name="master-close")
    else:
        fork_and_call(close, *ending, timeout_sec=180, task_name="handoff-close")
    return True
