"""Launch a quick seat's agent into its own herdr pane, first at quick up and again after each handoff."""

import contextlib
import functools
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from scripts import herdr_host
from scripts.claude_config import outside_login
from scripts.quick import authentication, paths, recipe, registry, room, seeds, tick
from scripts.quick.member import DIR_ENV, QUICK_ENV, SEAT_ENV, Member

WAIT_BARE_S = 60.0
SETTLE_S = 20.0
BIND_S = 90.0
POLL_S = 1.0
END_TIMEOUT_S = 120.0
SWARM_KEYS = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK", "AGENTIHOOKS_SWARM_LANE", "AGENTIHOOKS_AGENT_NAME")
FIRED = (
    "These schedules of your seat fired and no session read them. Do each once now, then run `agentihooks quick room`, "
    "which marks them read:\n"
)
Start = Callable[[list[str], dict[str, str]], int]


def argv(swarm: registry.Swarm, seat: registry.Seat, prompt_file: Path, base: Mapping[str, str]) -> list[str]:
    """The init-agent arguments of a seat; a routed Claude seat starts on the ordinary login where no account is
    registered, as the Codex router does by itself."""
    selection = seat.auth if seat.auth in ("default", "api") else f"named:{seat.account}"
    insists = seat.harness != "claude" or authentication.claude_registered(base)
    routed = ["--routed-only"] if insists else []
    policy = routed if seat.auth == "routed" else ["--auth", selection]
    return [
        *("--host", "herdr", "--pane", seat.pane_id, "--name", seat.name, "--agent", seat.harness),
        *("--dir", swarm.directory, "--prompt-file", str(prompt_file)),
        *policy,
    ]


def environ(base: Mapping[str, str], folder: Path, swarm: registry.Swarm, seat: registry.Seat) -> dict[str, str]:
    """The launch environment: the caller's, without swarm identity or wrapped mark, with the seat's quick variables."""
    kept = {key: value for key, value in outside_login(base).items() if key not in (*SWARM_KEYS, recipe.WRAPPED_ENV)}
    return {**kept, QUICK_ENV: swarm.quick_id, SEAT_ENV: seat.seat, DIR_ENV: str(folder)}


def opening(found: Member) -> str:
    """The seat's role seed, followed by its predecessor's handoff and the schedules that fired unread when the seat is
    being taken over."""
    seed = seeds.opening(found)
    if found.seat.state == registry.READY:
        return seed
    handed = paths.read_text(paths.handoff(found.folder, found.seat.seat)).strip()
    parts = [seed]
    if handed:
        parts.append(f"Your predecessor in this seat handed off. Continue from its handoff:\n\n{handed}")
    if fired := _fired(found):
        parts.append(FIRED + "\n".join(fired))
    return "\n\n".join(parts)


def _fired(found: Member) -> list[str]:
    """One line per text a schedule sent the seat that no session read: how often it fired and when last."""
    times: dict[str, list[int]] = {}
    for _, line in room.fired(found.folder, found.seat.seat):
        times.setdefault(line["text"], []).append(line["at"])
    return [
        f"- fired {len(at)} times, last {datetime.fromtimestamp(at[-1], UTC):%Y-%m-%d %H:%M} UTC: {text}"
        for text, at in times.items()
    ]


def init_agent(arguments: list[str], env: dict[str, str]) -> int:
    """Run agentihooks init-agent with ``arguments`` in ``env`` and return its exit status."""
    return subprocess.run([sys.executable, "-m", "scripts.init_agent", *arguments], env=env, check=False).returncode


def _write_opening(found: Member) -> Path:
    target = paths.opening(found.folder, found.seat.seat)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(opening(found))
    return target


def start_command(folder: Path, swarm: registry.Swarm, seat: registry.Seat, base: Mapping[str, str]) -> int:
    env = environ(base, folder, swarm, seat)
    exports = {name: env[name] for name in (QUICK_ENV, SEAT_ENV, DIR_ENV)}
    if "PATH" in base:
        exports["PATH"] = base["PATH"]
    seat_dir = paths.seat_dir(folder, seat.seat)
    recipe.forget(seat_dir)
    launcher = seat_dir / recipe.LAUNCHER
    launcher.write_text(recipe.script(seat.command, exports, seat_dir / recipe.PID, swarm.directory))
    launcher.chmod(0o700)
    return 0 if tick.LiveHerdr(env).run(seat.pane_id, launcher) else 1


def start_seat(folder: Path, swarm: registry.Swarm, seat: registry.Seat, base: Mapping[str, str], start: Start) -> int:
    """Open the seat's agent, or run its saved command, in its pane with its opening prompt."""
    prompt_file = _write_opening(Member(folder, swarm, seat))
    if recipe.kind(seat) == recipe.PROGRAM:
        return start_command(folder, swarm, seat, base)
    return start(argv(swarm, seat, prompt_file, base), environ(base, folder, swarm, seat))


def start_all(folder: Path, swarm: registry.Swarm, base: Mapping[str, str]) -> dict[str, int]:
    running: dict[str, subprocess.Popen[bytes]] = {}
    taken: dict[str, registry.Seat] = {}
    codes: dict[str, int] = {}
    try:
        for seat in swarm.seats[1:]:
            if seat.state not in (registry.READY, registry.PENDING):
                continue
            if registry.take(folder, seat.seat, seat.state, registry.LAUNCHING) is None:
                continue
            taken[seat.seat] = seat
            if recipe.kind(seat) == recipe.PROGRAM:
                _write_opening(Member(folder, swarm, seat))
                codes[seat.seat] = start_command(folder, swarm, seat, base)
                continue
            prompt_file = _write_opening(Member(folder, swarm, seat))
            command = [sys.executable, "-m", "scripts.init_agent", *argv(swarm, seat, prompt_file, base)]
            running[seat.seat] = subprocess.Popen(command, env=environ(base, folder, swarm, seat))
        for name, process in running.items():
            codes[name] = process.wait()
        return codes
    finally:
        deadline = time.monotonic() + BIND_S
        for name, seat in taken.items():
            recorded = codes.get(name) == 0 and (
                program_ready(folder, seat, sleep=time.sleep)
                if recipe.kind(seat) == recipe.PROGRAM
                else bound(folder, seat, sleep=time.sleep, wait_s=max(0.0, deadline - time.monotonic()))
            )
            state = registry.READY if codes.get(name) == 0 and recorded else registry.PENDING
            registry.set_state(folder, name, state)


def exited(
    seats: Sequence[registry.Seat],
    bare: Callable[[str], bool | None],
    *,
    wait_s: float = SETTLE_S,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """The seats whose agent exited back to a bare shell within ``wait_s`` of their launch."""
    watching = {seat.seat: seat.pane_id for seat in seats}
    gone: list[str] = []
    for _ in range(round(wait_s / POLL_S)):
        sleep(POLL_S)
        gone += [name for name, pane in watching.items() if bare(pane)]
        watching = {name: pane for name, pane in watching.items() if name not in gone}
        if not watching:
            break
    return sorted(gone)


def _recorded(folder: Path, before: registry.Seat) -> bool:
    swarm = registry.load(folder)
    seat = swarm.seat(before.seat) if swarm else None
    return seat is not None and seat.session_id not in ("", before.session_id)


def bound(folder: Path, before: registry.Seat, *, sleep: Callable[[float], None], wait_s: float = BIND_S) -> bool:
    """Whether the seat's new agent recorded a session other than its predecessor's within ``wait_s``."""
    for _ in range(round(wait_s / POLL_S)):
        if _recorded(folder, before):
            return True
        sleep(POLL_S)
    return _recorded(folder, before)


def program_ready(folder: Path, before: registry.Seat, *, sleep: Callable[[float], None]) -> bool:
    assert recipe.kind(before) == recipe.PROGRAM
    for _ in range(round(SETTLE_S / POLL_S)):
        if recipe.alive(paths.seat_dir(folder, before.seat)):
            return True
        sleep(POLL_S)
    return recipe.alive(paths.seat_dir(folder, before.seat))


def ready(folder: Path, before: registry.Seat, *, sleep: Callable[[float], None]) -> bool:
    if recipe.kind(before) == recipe.PROGRAM:
        return program_ready(folder, before, sleep=sleep)
    return bound(folder, before, sleep=sleep)


def relaunch(
    folder: Path,
    seat_name: str,
    base: Mapping[str, str],
    *,
    bare: Callable[[str], bool | None],
    start: Start = init_agent,
    wait_s: float = WAIT_BARE_S,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Start the successor of a pending seat once its pane is back at a bare shell; the outcome.

    A name asked for the seat is given only then, so an agent that did not end still ends by the old one. The pane is
    named again once the new session is recorded, as herdr drops a Codex pane's name when another session reports there.

    The seat stays launching while the successor is watched for SETTLE_S seconds, whatever ``wait_s`` says; one whose
    agent exits back to a bare shell in that window leaves the seat pending, and so does one whose agent never records
    its own session in the seat within BIND_S seconds more.
    """
    taken = registry.take(folder, seat_name, registry.PENDING, registry.LAUNCHING)
    swarm = registry.load(folder)
    if taken is None or swarm is None:
        return "not-pending"
    deadline = time.monotonic() + wait_s
    while not bare(taken.pane_id):
        if time.monotonic() >= deadline:
            registry.set_state(folder, seat_name, registry.PENDING)
            return "pane-busy"
        sleep(POLL_S)
    from scripts import launch_admission

    pending = True
    try:
        taken = registry.give_name(folder, taken)
        swarm = registry.load(folder) or swarm
        try:
            launch_admission.check(
                launch_admission.quick_environ({**base, DIR_ENV: str(folder), SEAT_ENV: taken.seat}, taken),
                taken.name,
                taken.harness,
                dry_run=True,
            )
        except RuntimeError as exc:
            return str(exc)
        base = launch_admission.quick_environ(base, taken)
        code = start_seat(folder, swarm, taken, base, start)
        gone = code != 0 or bool(exited([taken], bare, sleep=sleep))
        pending = gone or not ready(folder, taken, sleep=sleep)
        if not pending:
            with contextlib.suppress(OSError):
                herdr_host.rename_agent(taken.pane_id, taken.name, dict(base), timeout=0.0)
    finally:
        registry.set_state(folder, seat_name, registry.PENDING if pending else registry.READY)
    if code != 0:
        return f"failed-{code}"
    if gone:
        return "exited"
    return "unbound" if pending else "started"


def end_agent(name: str, pane_id: str) -> None:
    """End the agent session called ``name`` that runs in ``pane_id`` and keep the pane; one in any other pane lives
    on. Whether it ended shows as the pane going bare."""
    command = [sys.executable, "-m", "scripts.terminate_agent", name, "--type", "any", "--force-shared", "--keep-pane"]
    with contextlib.suppress(subprocess.TimeoutExpired):
        subprocess.run([*command, "--pane", pane_id], capture_output=True, check=False, timeout=END_TIMEOUT_S)


def force(
    folder: Path,
    seat_name: str,
    base: Mapping[str, str],
    *,
    bare: Callable[[str], bool | None],
    end: Callable[[str], None] | None = None,
    start: Start = init_agent,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """End a seat's live but unusable agent with its pane kept, then start its successor; the outcome.

    The agent is ended by the seat's saved name, then by its session when the pane is still busy, as the first
    master's session never carried that name. Only a session in the seat's own pane is ended; with none there, nothing
    is ended and the seat starts anew.

    The seat reads launching while its agent is ended, so no tick starts a successor the end could reach; the
    successor then waits up to WAIT_BARE_S for the pane to return to a bare shell. A seat being launched already
    has a successor coming and is not ended.
    """
    swarm = registry.load(folder)
    seat = swarm.seat(seat_name) if swarm else None
    if seat is None:
        return "no-seat"
    if seat.state == registry.LAUNCHING or registry.take(folder, seat_name, seat.state, registry.LAUNCHING) is None:
        return "launching"
    try:
        if recipe.kind(seat) == recipe.PROGRAM:
            if not recipe.stop(paths.seat_dir(folder, seat.seat)):
                return "unbound"
        else:
            ending = end or functools.partial(end_agent, pane_id=seat.pane_id)
            ending(seat.name)
            if seat.session_id and not bare(seat.pane_id):
                ending(seat.session_id)
    finally:
        registry.set_state(folder, seat_name, registry.PENDING)
    return relaunch(folder, seat_name, base, bare=bare, start=start, sleep=sleep)


def adopt(folder: Path, seat_name: str, pane_id: str, session_id: str, *, bare: Callable[[str], bool | None]) -> str:
    """Make the live session in ``pane_id`` the seat's ready occupant; the outcome.

    A pane another seat holds, a seat whose recorded pane still runs an agent and a seat being launched are never
    adopted.
    """
    swarm = registry.load(folder)
    seat = swarm.seat(seat_name) if swarm else None
    if swarm is None or seat is None:
        return "no-seat"
    holder = swarm.at_pane(pane_id)
    if holder is not None and holder.seat != seat_name:
        return f"pane-of-{holder.seat}"
    if seat.pane_id != pane_id and bare(seat.pane_id) is False:
        return "occupied"
    registry.release(folder, seat_name)
    return "adopted" if registry.adopt(folder, seat_name, pane_id, session_id) else "launching"
