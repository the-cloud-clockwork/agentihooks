"""Bring a quick seat back: what would stop its successor now, the tries after a failed start and the notice they leave
in the seat's pane."""

import json
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from scripts import herdr_host, owned_launches
from scripts.quick import launch, paths, recipe, registry
from scripts.quick.guard import QuickError
from scripts.quick.member import Member

RETRY_S = (60.0, 120.0, 240.0, 480.0)
CHECK_TIMEOUT_S = 120
NOTICE_FILE = "start-failed.txt"
STOP_AFTER = 2
STREAK_FILE = "retry-streak.json"
REASONS = {
    "pane-busy": "its pane did not return to a bare shell",
    "exited": "its agent ended right after the start",
    "unbound": "its agent started but never recorded its session in the seat",
}
NOTICE = """
agentihooks quick: {seat} did not start again: {reason}
It is tried again by itself for about 15 minutes after the first failure, then once an hour.
To start it at once, run this {where}:
  {restart}
"""
ANY_SHELL = "here or in any other shell"
API_START = (
    "the retry round holds no API endpoint or token of its own and starts this seat only when the pane's shell has "
    "them; otherwise run this in the master's pane: {restart}"
)
RETURN = """The last session of this seat is {session}. To return to it instead, run:
  {resume}
and have it run this first, or it ends again at its next stop:
  {adopt}
"""
NO_PANE = (
    "the pane of {seat} is closed and herdr opened no new one: {reason}; open a session in any pane with the seat's "
    "quick variables and have it run {adopt}"
)


class Panes(Protocol):
    """The herdr pane reads and the pane print a recovery uses."""

    def bare(self, pane_id: str) -> bool | None:
        """Whether only a shell runs in the pane; None when herdr cannot say."""
        ...

    def show(self, pane_id: str, text_file: Path) -> bool:
        """Print the file in the pane's shell."""
        ...


def _relaunch(folder: Path, seat: str, option: str) -> str:
    return shlex.join(["agentihooks", "quick", "relaunch", seat, "--folder", str(folder), option])


def restart(folder: Path, seat: registry.Seat) -> str:
    """The command that starts the seat's successor from any shell."""
    return _relaunch(folder, seat.seat, "--force")


def _where(seat: registry.Seat) -> str:
    return "in the master's pane, which holds the API endpoint and token" if seat.auth == "api" else ANY_SHELL


def api_start(folder: Path, seat: registry.Seat) -> str:
    """How an api seat that is down comes back; empty for any other seat."""
    if seat.auth != "api" or seat.state == registry.READY:
        return ""
    return API_START.format(restart=restart(folder, seat))


def resume(seat: registry.Seat) -> str:
    """The command that reopens the seat's last recorded session; empty when it has none."""
    if not seat.session_id:
        return ""
    words = ["codex", "resume"] if seat.harness == "codex" else ["claude", "--resume"]
    return shlex.join(["agentihooks", *words, seat.session_id])


def refusal(found: Member, base: Mapping[str, str], bare: Callable[[str], bool | None]) -> str:
    """Why the seat's successor could not start now, from a dry run of its real launch; empty when it could."""
    from scripts import launch_admission

    seat = found.seat
    if recipe.kind(seat) == recipe.PROGRAM:
        return ""
    if bare(seat.pane_id) is None:
        return f"herdr does not answer for pane {seat.pane_id}"
    env = launch.environ(launch_admission.quick_environ(base, seat), found.folder, found.swarm, seat)
    arguments = launch.argv(found.swarm, seat, paths.handoff(found.folder, seat.seat), base)
    command = [sys.executable, "-m", "scripts.init_agent", *arguments, "--dry-run"]
    try:
        done = subprocess.run(command, env=env, capture_output=True, text=True, check=False, timeout=CHECK_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return f"the check of its start did not end within {CHECK_TIMEOUT_S} s"
    if done.returncode == 0:
        return ""
    return (done.stderr.strip().splitlines() or [f"init-agent ended with exit {done.returncode}"])[-1]


def reason(found: Member, outcome: str, base: Mapping[str, str], bare: Callable[[str], bool | None]) -> str:
    if not outcome.startswith("failed-"):
        return REASONS.get(outcome, outcome)
    code = outcome.removeprefix("failed-")
    return refusal(found, base, bare) or f"init-agent ended with exit {code}; an error of its launch stands above"


def notice(folder: Path, seat: registry.Seat, reason: str) -> str:
    """What the seat's pane says after a failed start: the reason, the way back and the seat's last session."""
    text = NOTICE.format(seat=seat.seat, reason=reason, where=_where(seat), restart=restart(folder, seat))
    if not seat.session_id:
        return text
    adopt = _relaunch(folder, seat.seat, "--adopt")
    return text + RETURN.format(session=seat.session_id, resume=resume(seat), adopt=adopt)


STOPPED = """
agentihooks quick: {seat} failed to start the same way twice in a row and is not tried again by itself: {reason}
To start it, fix that and run this {where}:
  {restart}
"""


def stopped(folder: Path, seat: registry.Seat, why: str) -> str:
    """What the seat's pane says once the same reason has failed its start twice in a row: the reason and the way to
    start it again by hand."""
    return STOPPED.format(seat=seat.seat, reason=why, where=_where(seat), restart=restart(folder, seat))


def _streak_path(folder: Path, seat: str) -> Path:
    return paths.seat_dir(folder, seat) / STREAK_FILE


def bump_streak(folder: Path, seat: str, why: str) -> int:
    """How many times in a row the seat's own round has just failed its start with this same reason."""
    target = _streak_path(folder, seat)
    try:
        saved: dict[str, Any] = json.loads(target.read_text())
    except (OSError, ValueError):
        saved = {}
    count: int = saved.get("count", 0) + 1 if saved.get("reason") == why else 1
    target.write_text(json.dumps({"reason": why, "count": count}))
    return count


def forget_streak(folder: Path, seat: str) -> None:
    """Drop the seat's start-failure streak, once it starts, is adopted, or is asked to try again by hand."""
    _streak_path(folder, seat).unlink(missing_ok=True)


def blocked(folder: Path, seat: str) -> bool:
    """Whether the seat's own round already failed its start the same way twice in a row and tries no more."""
    try:
        saved = json.loads(_streak_path(folder, seat).read_text())
    except (OSError, ValueError):
        return False
    return int(saved.get("count", 0)) >= STOP_AFTER


def announce(found: Member, text: str, herdr: Panes) -> None:
    """Print ``text`` in the seat's pane, once per text and only while a bare shell runs there."""
    target = paths.seat_dir(found.folder, found.seat.seat) / NOTICE_FILE
    if paths.read_text(target) == text or not herdr.bare(found.seat.pane_id):
        return
    target.write_text(text)
    if not herdr.show(found.seat.pane_id, target):
        target.unlink()


def _announce(found: Member, reason: str, herdr: Panes) -> None:
    """Print the notice of this start failure in the seat's pane, once per reason and only while bare."""
    announce(found, notice(found.folder, found.seat, reason), herdr)


def persist(
    folder: Path,
    seat_name: str,
    base: Mapping[str, str],
    herdr: Panes,
    start: Callable[..., str],
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Start the seat's successor, and again after each wait of RETRY_S while it stays pending; the last outcome."""
    (paths.seat_dir(folder, seat_name) / NOTICE_FILE).unlink(missing_ok=True)
    outcome = start(folder, seat_name, base, bare=herdr.bare)
    for wait in (*RETRY_S, None):
        swarm = registry.load(folder)
        seat = swarm.seat(seat_name) if swarm else None
        if swarm is None or seat is None or seat.state == registry.READY:
            break
        if seat.state == registry.PENDING:
            found = Member(folder, swarm, seat)
            _announce(found, reason(found, outcome, base, herdr.bare), herdr)
        if wait is not None:
            sleep(wait)
            outcome = launch.relaunch(folder, seat_name, base, bare=herdr.bare, wait_s=0.0)
    return outcome


def _startable(folder: Path, seat_name: str, forced: bool) -> Member | None:
    """The seat when a relaunch would start it: a pending one, or a ready one that is forced."""
    swarm = registry.load(folder)
    seat = swarm.seat(seat_name) if swarm else None
    if swarm is None or seat is None or seat.state not in (registry.PENDING, *([registry.READY] if forced else [])):
        return None
    return Member(folder, swarm, seat)


def blocks_itself(folder: Path, seat_name: str, environ: Mapping[str, str], forced: bool) -> bool:
    """Whether a relaunch run here would wait for its own process to leave the seat's pane."""
    found = _startable(folder, seat_name, forced)
    return found is not None and bool(found.seat.pane_id) and found.seat.pane_id == environ.get("HERDR_PANE_ID")


def reopen(folder: Path, seat_name: str, environ: dict[str, str], forced: bool) -> None:
    """Give a seat whose herdr pane was closed a new one: beside a seat that still has its pane, else in a new tab."""
    found = _startable(folder, seat_name, forced)
    if found is None or not herdr_host.gone(found.seat.pane_id, environ):
        return
    directory = Path(found.swarm.directory)
    others = (seat.pane_id for seat in found.swarm.seats if seat.seat != seat_name)
    beside = next((pane for pane in others if not herdr_host.gone(pane, environ)), "")
    try:
        placed = (
            herdr_host.split_right(beside, directory, environ, 0.5)
            if beside
            else herdr_host.open_pane(directory, found.seat.name, {}, "tab", "", environ)
        )
    except (herdr_host.HerdrError, subprocess.TimeoutExpired) as exc:
        adopt = _relaunch(folder, seat_name, "--adopt")
        raise QuickError(NO_PANE.format(seat=seat_name, reason=exc, adopt=adopt)) from exc
    registry.move(folder, seat_name, placed.pane_id)


def detach(folder: Path, seat_name: str, environ: Mapping[str, str], forced: bool) -> None:
    """Run the relaunch outside the pane, so the pane's shell is bare again when the successor starts there."""
    command = [sys.executable, "-m", "scripts.quick.cli", "relaunch", seat_name, "--folder", str(folder)]
    owned_launches.job(
        lambda: subprocess.Popen(
            [*command, "--keep-trying", *(["--force"] if forced else [])],
            env=dict(environ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    )
