"""The quick tick: the round, run by the hourly safety nudge, that nudges idle engineers, tells seats of room lines,
relaunches pending seats and starts again an engineer whose agent exited or is signed out; it never types into a bare
shell. Its checks run every five minutes from the same cron job, for the master alone: time limits and task completion."""

import re
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast

from scripts import herdr_host
from scripts.quick import completion, grace, paths, recipe, recovery, registry, room, seeds
from scripts.quick.layout import MASTER
from scripts.swarm import limits
from scripts.swarm.pane import INPUT_RULE

NUDGE = "Quick swarm nudge: continue the next open stage of your plan, or tell the master what blocks you."
ROOM = "Quick swarm room: {count} message(s) for you; read them with `agentihooks quick room`."
NUDGE_EVERY_S = 600
READY_STATES = ("idle", "done")
SIGNED_OUT = re.compile(r"Not logged in · Run /login|Login reached its time limit")
Relaunch = Callable[[Path, str], str]
Row = dict[str, Any]


class Herdr(Protocol):
    """The herdr pane reads and prompt the quick tick uses."""

    def status(self, pane_id: str) -> str:
        """The agent status herdr reports for the pane."""
        ...

    def typed(self, pane_id: str) -> str:
        """Text waiting on the pane's input line."""
        ...

    def bare(self, pane_id: str) -> bool | None:
        """Whether only a shell runs in the pane; None when herdr cannot say."""
        ...

    def screen(self, pane_id: str) -> str:
        """The pane's visible text."""
        ...

    def prompt(self, pane_id: str, text: str) -> bool:
        """Submit ``text`` as a prompt to the pane's agent."""
        ...


@dataclass(frozen=True)
class LiveHerdr:
    """The live herdr server."""

    environ: dict[str, str]

    def status(self, pane_id: str) -> str:
        """The agent status herdr reports for the pane."""
        return herdr_host.agent_status(pane_id, self.environ)

    def typed(self, pane_id: str) -> str:
        """Text waiting on the pane's input line."""
        return herdr_host.typed(pane_id, self.environ)

    def bare(self, pane_id: str) -> bool | None:
        """Whether only a shell runs in the pane; None when herdr cannot say, as for a pane it no longer has."""
        from scripts.herdr_gc import bare_shell

        try:
            info = herdr_host.process_info(pane_id, self.environ)
        except (herdr_host.HerdrError, subprocess.TimeoutExpired):
            return None
        return bare_shell(info) if info.get("foreground_processes") else None

    def screen(self, pane_id: str) -> str:
        """The pane's visible text; empty when herdr cannot read the pane."""
        try:
            return herdr_host.screen(pane_id, self.environ)
        except (herdr_host.HerdrError, subprocess.TimeoutExpired):
            return ""

    def prompt(self, pane_id: str, text: str) -> bool:
        """Submit ``text`` as a prompt to the pane's agent."""
        return herdr_host.prompt(pane_id, text, self.environ)

    def run(self, pane_id: str, launcher: Path) -> bool:
        """Run the seat ``launcher`` script in the pane; False when herdr refuses it."""
        try:
            herdr_host.run(pane_id, launcher, self.environ)
        except (herdr_host.HerdrError, subprocess.TimeoutExpired):
            return False
        return True

    def show(self, pane_id: str, text_file: Path) -> bool:
        """Print the file in the pane's shell; False when herdr refuses it."""
        try:
            herdr_host.show(pane_id, text_file, self.environ)
        except (herdr_host.HerdrError, subprocess.TimeoutExpired):
            return False
        return True


def _stamp(folder: Path, seat: str, name: str) -> Path:
    return paths.seat_dir(folder, seat) / name


def _number(path: Path) -> float:
    try:
        return float(path.read_text().strip() or 0)
    except (OSError, ValueError):
        return 0.0


def _open_stages(folder: Path, seat: str) -> bool:
    done, total, _ = seeds.plan_state(paths.read_text(paths.plan(folder, seat)))
    return done < total


def _room_notice(folder: Path, seat: registry.Seat, herdr: Herdr, text: str = "") -> bool:
    """Tell the seat of its unread lines when one is newer than the line told last; the stamp holds that line's place,
    and one past every unread line is from a room that is gone or was read, so it starts again at zero."""
    if text:
        return herdr.prompt(seat.pane_id, text)
    places = room.places(folder, seat.seat)
    newest = places[-1] if places else 0
    told = _stamp(folder, seat.seat, "room.told")
    if newest < _number(told):
        told.write_text("0")
    if newest <= _number(told) or not herdr.prompt(seat.pane_id, ROOM.format(count=len(places))):
        return False
    told.write_text(str(newest))
    return True


def _nudge(folder: Path, seat: registry.Seat, herdr: Herdr, now: float) -> bool:
    nudged = _stamp(folder, seat.seat, "nudged.at")
    due = seat.seat != MASTER and _open_stages(folder, seat.seat) and now - _number(nudged) >= NUDGE_EVERY_S
    if not due or not herdr.prompt(seat.pane_id, NUDGE):
        return False
    nudged.write_text(str(now))
    return True


def _busy(seat: registry.Seat, herdr: Herdr) -> str:
    shell = herdr.bare(seat.pane_id)
    if shell is not False:
        return "skipped-bare" if shell else "skipped-unknown"
    if recipe.kind(seat) == recipe.PROGRAM:
        return "skipped-program"
    status = herdr.status(seat.pane_id)
    if status not in READY_STATES:
        return f"skipped-{status}"
    return "skipped-typed" if herdr.typed(seat.pane_id) else ""


def occupant(seat: registry.Seat, herdr: Herdr) -> bool:
    """Whether a live agent already sits in the seat's pane that this round never started: herdr still tracks an
    agent there, or the pane's process tree runs more than a bare shell."""
    return herdr.bare(seat.pane_id) is False or herdr.status(seat.pane_id) != "unknown"


def tell(folder: Path, seat: registry.Seat, herdr: Herdr, text: str = "") -> str:
    """Tell an idle seat, with nothing typed in its pane, that room lines wait for it; the outcome."""
    why = _busy(seat, herdr)
    if why:
        return why
    return "room" if _room_notice(folder, seat, herdr, text) else "idle"


def _ready_seat(folder: Path, seat: registry.Seat, herdr: Herdr, now: float) -> str:
    why = _busy(seat, herdr)
    if why:
        return why
    if _room_notice(folder, seat, herdr):
        return "room"
    return "nudged" if _nudge(folder, seat, herdr, now) else "idle"


def _footer(text: str) -> str:
    """The lines below the agent's input box, where the harness shows its status line; empty without a box."""
    lines = text.splitlines()
    rules = [index for index, line in enumerate(lines) if INPUT_RULE.match(line)]
    return "\n".join(lines[rules[-1] + 1 :]) if rules else ""


def _forced(folder: Path, seat: registry.Seat, herdr: Herdr, force: Relaunch, shell: bool | None) -> str:
    """Start again an engineer whose idle agent shows Claude's signed-out notice below its input box; empty if not."""
    if seat.seat == MASTER or shell is not False or _busy(seat, herdr):
        return ""
    if not SIGNED_OUT.search(_footer(herdr.screen(seat.pane_id))):
        return ""
    return f"signed-out-{force(folder, seat.seat)}"


def _kept_going(folder: Path, seat: registry.Seat) -> bool:
    """Whether the seat is a master that works on because the operator's keep going took back its handoff."""
    return seat.seat == MASTER and seat.state == registry.PENDING and grace.withdrawn(folder)


def _missed(folder: Path, seat: registry.Seat) -> bool:
    """Whether a schedule fired for a seat whose handoff waits and its session was not told of that line yet."""
    fired = room.fired(folder, seat.seat) if seat.state == registry.PENDING else []
    return bool(fired) and fired[-1][0] > _number(_stamp(folder, seat.seat, "room.told"))


def _outcome(folder: Path, seat: registry.Seat, herdr: Herdr, relaunch: Relaunch, now: float, force: Relaunch) -> str:
    if seat.state == registry.PENDING:
        if recovery.blocked(folder, seat.seat):
            return "blocked"
        shell = herdr.bare(seat.pane_id)
        if signed_out := _forced(folder, seat, herdr, force, shell):
            return signed_out
        if occupant(seat, herdr):
            if _kept_going(folder, seat):
                return _ready_seat(folder, seat, herdr, now)
            return tell(folder, seat, herdr) if _missed(folder, seat) else "occupied"
        if shell:
            return f"relaunched-{relaunch(folder, seat.seat)}"
        return "pending"
    if seat.state == registry.LAUNCHING and herdr.bare(seat.pane_id) and registry.release(folder, seat.seat):
        return f"relaunched-{relaunch(folder, seat.seat)}"
    if seat.state != registry.READY:
        return seat.state
    exited = seat.seat != MASTER and herdr.bare(seat.pane_id)
    if exited and registry.take(folder, seat.seat, registry.READY, registry.PENDING):
        return f"revived-{relaunch(folder, seat.seat)}"
    return _forced(folder, seat, herdr, force, exited) or _ready_seat(folder, seat, herdr, now)


def _track(folder: Path, seat_name: str, outcome: str, base: Mapping[str, str], herdr: Herdr) -> None:
    """Remember this round's own try at the seat, so the same reason failing its start twice in a row stops the
    round trying it a third time; show that reason in the seat's pane once it does."""
    swarm = registry.load(folder)
    seat = swarm.seat(seat_name) if swarm else None
    if swarm is None or seat is None:
        return
    if seat.state == registry.READY:
        recovery.forget_streak(folder, seat_name)
        return
    found = recovery.Member(folder, swarm, seat)
    why = recovery.reason(found, outcome, base, herdr.bare)
    if recovery.bump_streak(folder, seat_name, why) >= recovery.STOP_AFTER:
        recovery.announce(found, recovery.stopped(folder, seat, why), cast(recovery.Panes, herdr))


def round_for(folder: Path, herdr: Herdr, relaunch: Relaunch, now: float, force: Relaunch) -> list[Row]:
    """One tick over one quick swarm: an outcome per seat; ``force`` ends a signed-out agent and starts it again."""
    swarm = registry.load(folder)
    if swarm is None:
        return []
    return [{"seat": seat.seat, "outcome": _outcome(folder, seat, herdr, relaunch, now, force)} for seat in swarm.seats]


def run_round(environ: Mapping[str, str], herdr: Herdr | None = None) -> list[Row]:
    """One tick over every live quick swarm on this host, run by the hourly safety nudge round."""
    from scripts.quick import launch

    live = herdr or LiveHerdr(dict(environ))

    def relaunch(folder: Path, seat: str) -> str:
        outcome = launch.relaunch(folder, seat, environ, bare=live.bare, wait_s=0.0)
        _track(folder, seat, outcome, environ, live)
        return outcome

    def force(folder: Path, seat: str) -> str:
        outcome = launch.force(folder, seat, environ, bare=live.bare)
        _track(folder, seat, outcome, environ, live)
        return outcome

    now = time.time()
    rows: list[Row] = []
    for folder in paths.folders(environ):
        rows += [{"folder": str(folder), **row} for row in round_for(folder, live, relaunch, now, force)]
    return rows


def _tried(start: Callable[[], str], folder: Path, seat: str, environ: Mapping[str, str], herdr: Herdr) -> str:
    """The outcome of one start of the five minute check, kept for the seat's streak; a start that raises is an
    outcome too, so it reaches the master and the end of the tries."""
    try:
        outcome = start()
    except (OSError, subprocess.SubprocessError, herdr_host.HerdrError) as error:
        outcome = f"error-{type(error).__name__}"
    _track(folder, seat, outcome, environ, herdr)
    return outcome


def _row(folder: Path, seat: registry.Seat, outcome: str) -> list[Row]:
    return [{"folder": str(folder), "seat": seat.seat, "outcome": outcome}] if outcome else []


def _replaced(folder: Path, seat: registry.Seat, herdr: Herdr, now: float, force: Relaunch) -> str:
    """Replace the crew member when it is measured unresponsive; the outcome, empty when nothing was done."""
    from scripts.quick import silence

    try:
        return silence.replace(folder, seat, herdr, now, force)
    except (OSError, subprocess.SubprocessError, herdr_host.HerdrError) as error:
        return f"replace-failed-{type(error).__name__}"


def _successor(folder: Path, seat: registry.Seat, herdr: Herdr, now: float, relaunch: Relaunch) -> str:
    """Start the successor a replacement still owes the seat; the outcome. A seat whose start failed the same way
    twice in a row is tried no more, as in the hourly round."""
    from scripts.quick import silence

    if recovery.blocked(folder, seat.seat):
        return "successor-blocked"
    return silence.finish(folder, seat, herdr, now, relaunch)


def checks(environ: Mapping[str, str], herdr: Herdr | None = None, now: float | None = None) -> list[Row]:
    """The step between the hourly rounds, for every live quick swarm on this host. For its master: its time limits at
    half the time and at the deadline, the task completion round when one is due, and the word that room lines wait.
    For its crew: a member measured unresponsive for over an hour is replaced in place, once, and a replacement whose
    successor did not start is finished here once the seat's pane is a bare shell."""
    from scripts.quick import launch, silence

    live = herdr or LiveHerdr(dict(environ))
    at = time.time() if now is None else now

    def force(folder: Path, seat: str) -> str:
        return _tried(lambda: launch.force(folder, seat, environ, bare=live.bare), folder, seat, environ, live)

    def relaunch(folder: Path, seat: str) -> str:
        again = launch.relaunch
        return _tried(lambda: again(folder, seat, environ, bare=live.bare, wait_s=0.0), folder, seat, environ, live)

    rows: list[Row] = []
    for folder in paths.folders(environ):
        swarm = registry.load(folder)
        master = swarm.seat(MASTER) if swarm else None
        if swarm is None or master is None:
            continue
        for seat in silence.owed(folder, swarm):
            rows += _row(folder, seat, _successor(folder, seat, live, at, relaunch))
        for seat in silence.crew(swarm):
            rows += _row(folder, seat, _replaced(folder, seat, live, at, force))
        for text in limits.notices(str(folder), datetime.fromtimestamp(at, UTC)):
            room.post(folder, "time-limits", MASTER, text, int(at))
        check = completion.start(folder, environ, at)
        works = master.state == registry.READY or _kept_going(folder, master) or _missed(folder, master)
        outcome = tell(folder, master, live) if works else master.state
        rows.append({"folder": str(folder), "seat": MASTER, "check": check, "outcome": outcome})
    return rows
