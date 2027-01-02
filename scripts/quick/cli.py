"""agentihooks quick: start, inspect, message, hand off and stop a quick swarm."""

import argparse
import dataclasses
import json
import os
import shlex
import sys
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from scripts import herdr_host
from scripts.quick import (
    grace,
    guard,
    handoff,
    launch,
    layout,
    member,
    paths,
    recipe,
    recovery,
    registry,
    room,
    root_cron,
    tick,
)
from scripts.quick import names as crew_names
from scripts.quick.guard import QuickError
from scripts.swarm import operator_grace, safety_nudge

NOT_MEMBER = "this session is not a member of a quick swarm: run it from a quick swarm pane"
UNBOUND = (
    "agentihooks quick: {seat} started but its agent never recorded its session in the seat, so the seat stays "
    "pending; from the pane it runs in, run agentihooks quick relaunch {seat} --folder {folder} --adopt"
)
PANE_OF = "agentihooks quick: {seat} adopts only from inside its own pane, {pane}; run there: {command}"
NO_START = (
    "handoff refused: the successor cannot start now: {reason}\n"
    "This session stays open; run the command again once that is fixed."
)
NO_ROUND = (
    "agentihooks quick: the hourly round could not be installed ({reason}); the swarm starts without it, so nobody "
    "nudges an idle engineer, and a start that fails is tried again for about 15 minutes only"
)
NOT_RENAMED = (
    "agentihooks quick: herdr did not take the name {name} for this pane; the master's next session starts under it"
)
NAMED_ADOPT = "--name starts the seat's agent again and --adopt keeps the one that runs; use one of them"
STOP_NOW = ", or run agentihooks quick stop --now when he told you to stop it"
DETACHED = "{seat} starts in this pane now that this command has ended; if it cannot, the reason is printed here"


def parser() -> argparse.ArgumentParser:
    """The agentihooks quick command line."""
    root = argparse.ArgumentParser(prog="agentihooks quick", description="A herdr-only master and engineers")
    sub = root.add_subparsers(dest="command", required=True)
    up = sub.add_parser("up", help="Split this herdr pane's tab and launch the engineers; this session is master")
    up.add_argument("--agents", type=int, default=layout.DEFAULT_AGENTS, help="Agents with the master, 2 to 5")
    up.add_argument("--harness", default="claude", help="Engineer harness, or one per engineer: claude,codex,program")
    up.add_argument(
        "--command",
        dest="command_argv",
        default="",
        help="JSON argument list every engineer runs instead of its built in launch",
    )
    up.add_argument(
        "--engineer-command",
        action="append",
        help="N=JSON argument list engineer N runs instead of the common command",
    )
    up.add_argument(
        "--auth",
        default="",
        help="routed, default, api or named:reference; one choice or one per engineer; default is routed, or api "
        "by itself for a master that runs on an inherited API token with no account registered",
    )
    up.add_argument("--dir", default="", help="Directory the engineers work in; default the current one")
    up.add_argument("--names", help="Session name of each engineer in pane order, kept at every later start: a,b,c")
    up.add_argument("--master-name", help="Session name of the master's seat, kept at every later start")
    sub.add_parser("status", help="Print every seat of this session's quick swarm")
    given = sub.add_parser("handoff", help="Accept this seat's Handoff v2 and start its successor in this pane")
    given.add_argument("document", nargs="?", default="", help="Handoff v2 file; default the seat's handoff")
    given.add_argument(
        "--reason",
        default="",
        help="Why this handoff was asked for, recycle for the context limit; a master's held handoff is withdrawn "
        "by code only when its own session really compacts and this was recycle",
    )
    again = sub.add_parser("relaunch", help="Start the successor of a seat that handed off")
    again.add_argument("seat")
    again.add_argument("--folder", default="", help="Quick folder; default the one of this session's quick swarm")
    again.add_argument(
        "--name", help="End the seat's live agent as --force does and start it again under this session name, for good"
    )
    kind = again.add_mutually_exclusive_group()
    kind.add_argument(
        "--force", action="store_true", help="End the seat's live agent with its pane kept, then start again"
    )
    kind.add_argument(
        "--adopt", action="store_true", help="Record this live session and its herdr pane as the seat's occupant"
    )
    again.add_argument(
        "--keep-trying",
        action="store_true",
        help="Try again for about 15 minutes while the start fails, and print each reason in the seat's pane",
    )
    send = sub.add_parser("send", help="Post a message to another seat through the room")
    send.add_argument("to")
    send.add_argument("text")
    sub.add_parser("room", help="Print the room messages sent to this seat since it last read")
    ticked = sub.add_parser("tick", help="Run one quick tick over every live quick swarm")
    ticked.add_argument(
        "--checks",
        action="store_true",
        help="Only the masters' time limits, the task completion rounds that are due and the replacement of a silent "
        "crew member",
    )
    checked = sub.add_parser("review", help="Run one task completion round now and post what is not finished")
    checked.add_argument("--folder", default="", help="Quick folder; default the one of this session's quick swarm")
    rooted = sub.add_parser(
        "root-cron", help="Print the master's Session Root Cron and its reminders, or add and remove a reminder"
    )
    rooted.add_argument("action", nargs="?", choices=("add", "remove"), help="Change the reminders")
    rooted.add_argument("value", nargs="?", default="", help="The reminder to add, or the number of one to remove")
    rooted.add_argument(
        "--durable",
        action="store_true",
        help="Add it as the durable cron of the master's seat, for a harness with no session cron",
    )
    stopped = sub.add_parser("stop", help="Stop this session's quick swarm, keeping its seat folders")
    stopped.add_argument("--now", action="store_true", help="Also while the operator still talks to the master")
    return root


def _harnesses(value: str, engineers: int) -> list[str]:
    names = [name.strip() for name in value.split(",") if name.strip()]
    if len(names) == 1:
        return names * engineers
    if len(names) != engineers:
        raise QuickError(f"--harness names {len(names)} harnesses for {engineers} engineers")
    return names


def _swarm_for(
    args: argparse.Namespace, environ: dict[str, str], caller: str, quick_id: str, directory: Path
) -> registry.Swarm:
    from scripts.quick.authentication import default_auth, master_auth, selections

    names = layout.seats(args.agents)
    harnesses = _harnesses(args.harness, len(names) - 1)
    policies = selections(args.auth or default_auth(environ), harnesses, environ)
    commands = recipe.recipes(
        args.command_argv, args.engineer_command or [], harnesses, {**environ, "PWD": str(directory)}
    )
    titles = crew_names.crew(quick_id, names, args.names, args.master_name, caller, environ)
    panes = layout.build(caller, args.agents, layout.HerdrPanes(directory, environ))
    harness = environ.get("AGENTIHOOKS_TARGET") or "claude"
    session = environ.get("CLAUDE_CODE_SESSION_ID", "")
    master = registry.Seat(1, names[0], caller, harness, titles[0], session_id=session, auth=master_auth(environ))
    engineers = [
        registry.Seat(position, name, pane, harness, title, auth=mode, account=account, command=command)
        for position, (name, pane, harness, title, (mode, account), command) in enumerate(
            zip(names[1:], panes[1:], harnesses, titles[1:], policies, commands, strict=True), 2
        )
    ]
    return registry.Swarm(quick_id, str(directory), (master, *engineers))


def _launch_registry(folder: Path) -> registry.Swarm:
    saved = registry.load(folder)
    if saved is None:
        raise QuickError("quick swarm registry disappeared during startup")
    return saved


def _up(args: argparse.Namespace, environ: dict[str, str]) -> int:
    caller = guard.require(environ)
    directory = Path(args.dir or os.getcwd()).resolve()
    if not directory.is_dir():
        raise QuickError("the requested engineer directory is unavailable")
    quick_id = paths.quick_id(environ)
    folder = paths.folder_for(environ, quick_id, directory)
    with paths.host_locked(environ):
        if registry.load(folder) is not None:
            raise QuickError(f"quick swarm {quick_id} is already up; see agentihooks quick status")
        try:
            safety_nudge.install(environ)
        except (RuntimeError, OSError) as error:
            print(NO_ROUND.format(reason=error), file=sys.stderr)
        swarm = _swarm_for(args, environ, caller, quick_id, directory)
        paths.create(folder, [seat.seat for seat in swarm.seats])
        registry.save(folder, swarm)
        paths.register(environ, quick_id, folder)
    if args.master_name is not None and not environ.get("AGENTIHOOKS_SWARM"):
        title = swarm.seats[0].name
        if not herdr_host.rename_agent(caller, title, environ):
            print(NOT_RENAMED.format(name=title), file=sys.stderr)
    started = launch.start_all(folder, swarm, environ)
    exited = launch.exited(swarm.seats[1:], tick.LiveHerdr(environ).bare)
    pending = {seat.seat for seat in _launch_registry(folder).seats[1:] if seat.state == registry.PENDING}
    failed = sorted({name for name, code in started.items() if code != 0} | set(exited) | pending)
    for name in failed:
        registry.set_state(folder, name, registry.PENDING)
    print(json.dumps({"quick_id": quick_id, "folder": str(folder), "started": started}))
    for seat in _launch_registry(folder).seats:
        print(json.dumps(_status_row(seat)))
    if failed:
        print(f"agentihooks quick: {', '.join(failed)} did not start; the next round retries it", file=sys.stderr)
    return 1 if failed else 0


def _member(environ: Mapping[str, str]) -> member.Member:
    found = member.find(environ)
    if found is None:
        raise QuickError(NOT_MEMBER)
    return found


def _status_row(seat: registry.Seat) -> dict[str, object]:
    row: dict[str, object] = {key: value for key, value in dataclasses.asdict(seat).items() if key != "command"}
    row["auth"], row["account"] = recipe.auth(seat)
    if seat.position > 1:
        row["automatic_tiers"] = recipe.kind(seat) != recipe.PROGRAM and seat.auth == "routed"
    return {**row, "identity": recipe.identity(seat), "capabilities": recipe.capabilities(seat)}


def _status(environ: Mapping[str, str]) -> int:
    found = _member(environ)
    herdr = tick.LiveHerdr(dict(environ))
    for seat in found.swarm.seats:
        ways = {"resume": recovery.resume(seat), "restart": recovery.restart(found.folder, seat)}
        if told := recovery.api_start(found.folder, seat):
            ways["api_start"] = told
        if seat.state == registry.PENDING and tick.occupant(seat, herdr):
            adopt = ["agentihooks", "quick", "relaunch", seat.seat, "--folder", str(found.folder), "--adopt"]
            ways["occupied"] = shlex.join(adopt)
        print(json.dumps({**_status_row(seat), **ways}))
    return 0


def _handoff(document: str, environ: Mapping[str, str], reason: str = "") -> int:
    found = _member(environ)
    refusal = recovery.refusal(found, environ, tick.LiveHerdr(dict(environ)).bare)
    if refusal:
        print(NO_START.format(reason=refusal), file=sys.stderr)
        return 1
    problems = handoff.accept(found, Path(document).expanduser() if document else None, reason)
    if problems:
        print("handoff refused; fix the document and run the command again:", file=sys.stderr)
        print("\n".join(f"- {problem}" for problem in problems), file=sys.stderr)
        return 1
    if grace.holds(found):
        print(f"handoff accepted and held: {operator_grace.HELD[1]}")
        return 0
    print(f"handoff accepted: this session ends at its next stop and its successor starts in {found.seat.pane_id}")
    return 0


def _folder(args: argparse.Namespace, environ: Mapping[str, str]) -> Path:
    return Path(args.folder) if args.folder else _member(environ).folder


def _relaunch(args: argparse.Namespace, environ: dict[str, str]) -> int:
    seat, folder = args.seat, _folder(args, environ)
    recovery.forget_streak(folder, seat)
    name = "" if args.name is None else crew_names.renamed(folder, seat, args.name, environ)
    forced = args.force or bool(name)
    if forced:
        if seat == layout.MASTER:
            _hold(folder, environ)
        registry.release(folder, seat)
    if name:
        registry.ask_name(folder, seat, name)
    if not args.keep_trying and recovery.blocks_itself(folder, seat, environ, forced):
        recovery.detach(folder.resolve(), seat, environ, forced)
        print(DETACHED.format(seat=seat))
        return 0
    recovery.reopen(folder, seat, environ, forced)
    live = tick.LiveHerdr(environ)
    start = launch.force if forced else launch.relaunch
    if args.keep_trying:
        outcome = recovery.persist(folder, seat, environ, live, start)
    else:
        outcome = start(folder, seat, environ, bare=live.bare)
    print(outcome)
    if outcome == "unbound":
        print(UNBOUND.format(seat=seat, folder=folder), file=sys.stderr)
    return 0 if outcome == "started" else 1


def _adopt(seat: str, folder: str, environ: dict[str, str]) -> int:
    pane, session = guard.require(environ), environ.get("CLAUDE_CODE_SESSION_ID", "")
    outcome = launch.adopt(Path(folder), seat, pane, session, bare=tick.LiveHerdr(environ).bare)
    print(outcome)
    if outcome.startswith("pane-of-"):
        swarm = registry.load(Path(folder))
        target = swarm.seat(seat) if swarm else None
        if target is not None:
            command = shlex.join(["agentihooks", "quick", "relaunch", seat, "--folder", folder, "--adopt"])
            print(PANE_OF.format(seat=seat, pane=target.pane_id, command=command), file=sys.stderr)
    return 0 if outcome == "adopted" else 1


def _send(to: str, text: str, environ: Mapping[str, str]) -> int:
    found = _member(environ)
    target = found.swarm.seat(to)
    if target is None:
        raise QuickError(f"quick swarm {found.swarm.quick_id} has no seat {to}")
    room.post(found.folder, found.seat.seat, to, text, int(time.time()))
    print(f"posted to {to}: {tick.tell(found.folder, target, tick.LiveHerdr(dict(environ)))}")
    return 0


def _room(environ: Mapping[str, str]) -> int:
    found = _member(environ)
    for line in room.unread(found.folder, found.seat.seat):
        print(f"{line['from']} -> {line['to']}: {line['text']}")
    return 0


def _review(folder: Path, environ: dict[str, str]) -> int:
    from scripts.quick import completion, reviewer

    print(completion.review(folder, reviewer.judge(folder, environ), datetime.now(UTC)))
    swarm = registry.load(folder)
    master = swarm.seat(layout.MASTER) if swarm else None
    if master and master.state == registry.READY:
        tick.tell(folder, master, tick.LiveHerdr(environ))
    return 0


def _durable_runs(found: member.Member) -> bool:
    """Whether the scheduler already holds the Session Root Cron as an open cron aimed at the master's seat."""
    from scripts.scheduler import commands

    slot = commands.target_slot("seat", f"{layout.MASTER}@{found.swarm.quick_id}")
    aimed: dict[str, object] = {"kind": "quick", "folder": str(found.folder), "seat": layout.MASTER}
    return any(
        view["payload"] == root_cron.PROMPT and any(aimed.items() <= target.items() for target in view["targets"])
        for view in commands.entries(commands.seat_home(commands.connect(), slot), "cron")
    )


def _durable(found: member.Member) -> int:
    """Add the Session Root Cron as the durable cron of the master's seat, once, and keep the time it runs since."""
    from scripts.inbox.store import InboxError
    from scripts.scheduler import cli as scheduler
    from scripts.scheduler import commands

    address = f"{layout.MASTER}@{found.swarm.quick_id}"
    try:
        runs = _durable_runs(found)
    except (commands.CommandError, InboxError) as error:
        raise QuickError(str(error)) from error
    if runs:
        print(f"the {root_cron.NAME} already runs as the durable cron of {address}")
    elif scheduler.cron(["add", "--expr", root_cron.EXPR, "--tz", "UTC", "--seat", address, root_cron.PROMPT]):
        return 1
    root_cron.keep_durable(found.folder, time.time())
    return 0


def _root_cron(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    """Print the Session Root Cron call, its last firing and its reminders, after adding or removing one; with
    --durable add it as the durable cron of the master's seat instead."""
    found = _member(environ)
    if args.durable and args.action:
        raise QuickError("--durable adds the cron and takes no reminder; add the reminder in a second command")
    if args.durable:
        return _durable(found)
    try:
        if args.action == "add":
            root_cron.add(found.folder, args.value)
        elif args.action == "remove":
            root_cron.remove(found.folder, int(args.value))
    except ValueError as error:
        raise QuickError(str(error)) from error
    print(root_cron.CALL)
    print(root_cron.last(found.folder))
    print(root_cron.following(found.folder, time.time()))
    return 0


def _hold(folder: Path, environ: dict[str, str], way_out: str = "") -> None:
    """Refuse to end or replace the live master while the operator talks to it; one that has died is never held."""
    swarm = registry.load(folder)
    master = swarm.seat(layout.MASTER) if swarm else None
    if master is None or not grace.held(folder):
        return
    bare = tick.LiveHerdr(environ).bare(master.pane_id)
    if bare is False or (bare is None and not herdr_host.gone(master.pane_id, environ)):
        raise QuickError(operator_grace.STAYS.format(name=master.seat) + way_out)


def _stop(now: bool, environ: dict[str, str]) -> int:
    found = _member(environ)
    if not now:
        _hold(found.folder, environ, STOP_NOW)
    with paths.host_locked(environ):
        registry.path(found.folder).unlink(missing_ok=True)
        room.close(found.folder)
        paths.unregister(environ, found.swarm.quick_id)
    print(f"stopped quick swarm {found.swarm.quick_id}; seat folders stay in {found.folder}")
    return 0


def _run(args: argparse.Namespace, environ: dict[str, str]) -> int:
    if args.command == "up":
        return _up(args, environ)
    if args.command == "handoff":
        return _handoff(args.document, environ, args.reason)
    if args.command == "relaunch" and args.adopt:
        if args.name is not None:
            raise QuickError(NAMED_ADOPT)
        return _adopt(args.seat, str(_folder(args, environ)), environ)
    if args.command == "relaunch":
        return _relaunch(args, environ)
    if args.command == "send":
        return _send(args.to, args.text, environ)
    if args.command == "tick":
        print(json.dumps(tick.checks(environ) if args.checks else tick.run_round(environ)))
        return 0
    if args.command == "review":
        return _review(Path(args.folder) if args.folder else _member(environ).folder, environ)
    if args.command == "stop":
        return _stop(args.now, environ)
    if args.command == "root-cron":
        return _root_cron(args, environ)
    commands = {"status": _status, "room": _room}
    return commands[args.command](environ)


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """agentihooks quick up|status|handoff|relaunch|send|room|tick|stop."""
    args = parser().parse_args(argv)
    try:
        return _run(args, dict(os.environ if environ is None else environ))
    except QuickError as error:
        print(f"agentihooks quick: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
