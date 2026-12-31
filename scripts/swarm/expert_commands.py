"""The expert verb of the swarm command line: the mission template, starting and stopping a lineage, where each
lineage stands, the mission an expert reads and the mission proof a lineage ends on.

Starting and stopping belong to the master of the swarm and the operator. An expert reads the mission of its own
lineage and no other, and it alone completes that lineage, on a mission proof that passes.
"""

import argparse
import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.gates import Who
from scripts.handoff import check
from scripts.handoff import expert as handoff_expert
from scripts.handoff.resolve import Resolver
from scripts.handoff.transfers import now_ms
from scripts.swarm import clearance, expert_launch, expert_lineage, expert_mission, expert_seat, ledger_events, limits
from scripts.swarm.store import AgentRecord, SwarmError, store_errors

VACANT = "no expert yet"
ORPHAN = "--from names the session a handoff document comes from; give the document with --handoff"
ONLY = "only the expert that works a running lineage completes it, from its own session"
LANDS = "{name} lands only from its own session, while it holds the seat of its running lineage"
REFUSED = "mission proof refused; fix what it names and run the command again:"
UNNAMED = (
    "{lineage} started, but the operator's time limits could not be read or saved ({error}); "
    "`agentihooks swarm {slug} expert status` names it on them"
)
SEATED = (
    "{name} works lineage {lineage}, which still runs: an expert leaves its seat by a handoff, "
    "`agentihooks swarm {slug} handoff <doc>`, or by a mission proof, `agentihooks swarm {slug} expert complete <proof>`"
)


def register(sub: Any) -> None:
    """Add the expert verb and its actions to the swarm command parser."""
    actions = sub.add_parser("expert").add_subparsers(dest="action", required=True)
    actions.add_parser("template").set_defaults(handler=cmd_template)
    cannot = actions.add_parser("cannot")
    cannot.add_argument("--note", required=True)
    cannot.set_defaults(handler=cmd_cannot)
    start = actions.add_parser("start")
    start.add_argument("mission")
    start.add_argument("--effort", default=None)
    placement = start.add_mutually_exclusive_group()
    placement.add_argument("--workstation", action="store_true")
    placement.add_argument("--hive", default="")
    start.add_argument("--handoff", default="")
    start.add_argument("--from", dest="source", default="")
    start.set_defaults(handler=cmd_start)
    update = actions.add_parser("set")
    update.add_argument("lineage")
    placement = update.add_mutually_exclusive_group(required=True)
    placement.add_argument("--workstation", action="store_true")
    placement.add_argument("--hive", default="")
    update.set_defaults(handler=cmd_set)
    status = actions.add_parser("status")
    status.add_argument("lineage", nargs="?", default="")
    status.add_argument("--json", action="store_true")
    status.set_defaults(handler=cmd_status)
    stop = actions.add_parser("stop")
    stop.add_argument("lineage")
    stop.add_argument("--note", required=True)
    stop.set_defaults(handler=cmd_stop)
    mission = actions.add_parser("mission")
    mission.add_argument("lineage", nargs="?", default="")
    mission.set_defaults(handler=cmd_mission)
    complete = actions.add_parser("complete")
    complete.add_argument("proof")
    complete.set_defaults(handler=cmd_complete)
    proof = actions.add_parser("proof")
    proof.add_argument("lineage")
    proof.set_defaults(handler=cmd_proof)


def cmd_template(store: Any, args: argparse.Namespace) -> None:
    """Print the mission template a master fills before it starts a lineage."""
    print(expert_mission.TEMPLATE, end="")


def cmd_set(store: Any, args: argparse.Namespace) -> None:
    store.config(args.slug)
    _starter(store, args.slug)
    lineage = (
        expert_lineage.mark_hive(store, args.slug, args.lineage, args.hive)
        if getattr(args, "hive", "")
        else expert_lineage.mark_workstation(store, args.slug, args.lineage)
    )
    print(json.dumps(asdict(lineage)))


def cmd_start(store: Any, args: argparse.Namespace) -> None:
    """Save the mission file and open a running lineage for it, for the master or the operator. Given a handoff
    document, the lineage starts from it: its first expert continues the session the document comes from."""
    store.config(args.slug)
    by = _starter(store, args.slug)
    path, text = _document(args.mission, "mission")
    handed = _start_handoff(store, args)
    at = now_ms()
    effort = args.effort if args.effort is not None else expert_launch.policy().effort_max
    if hive := getattr(args, "hive", ""):
        lineage = expert_lineage.start_hive(store, args.slug, text, str(path), effort, (by, at), hive)
    else:
        start = expert_lineage.start_workstation if args.workstation else expert_lineage.start
        lineage = start(store, args.slug, text, str(path), effort, by, at)
    if handed:
        author = AgentRecord(args.source or by, "", lineage.id, seat=lineage.seat)
        expert_seat.keep_handoff(store, args.slug, lineage, author, handoff_expert.SEED, handed, at)
    row = asdict(lineage)
    if not lineage.hive:
        row.pop("hive")
    print(json.dumps(row))
    try:
        name_limits(store, args.slug)
    except (OSError, *store_errors()) as exc:
        print(UNNAMED.format(lineage=lineage.id, slug=args.slug, error=exc), file=sys.stderr)


def _start_handoff(store: Any, args: argparse.Namespace) -> str:
    """The Handoff v2 document a lineage is started from, empty when none is given; one that does not conform is
    refused with its faults, and a session named without a document is refused."""
    if not args.handoff:
        if args.source:
            raise SwarmError(ORPHAN)
        return ""
    _, text = _document(args.handoff, "handoff document")
    found = check.problems(text, Resolver(args.slug, store.redis))
    if found:
        raise SwarmError(check.refusal(found))
    return text


def name_limits(store: Any, slug: str) -> None:
    """Name each running lineage on the operator's open time limits its mission quotes, on the computer that keeps
    them; a lineage whose saved mission cannot be read is passed over."""
    if all(limit.who for limit in limits.opened(slug)):
        return
    for lineage in expert_lineage.running(store, slug):
        try:
            text = expert_lineage.mission(store, slug, lineage)
        except SwarmError:
            continue
        order = check.section(text, expert_mission.HEADINGS[0])
        limits.staff(slug, order, lineage.id, datetime.fromtimestamp(lineage.started_at // 1000, UTC))


def cmd_status(store: Any, args: argparse.Namespace) -> None:
    """Print where each running lineage stands, or the one named, running or ended: its state, its effort, its expert,
    its mission and, while it runs, its last failed launch and what its launch waits for. The time limits the running
    lineages work on get their names first."""
    store.config(args.slug)
    name_limits(store, args.slug)
    if args.lineage:
        rows = [expert_lineage.get(store, args.slug, args.lineage)]
    else:
        rows = expert_lineage.running(store, args.slug)
    policy = asdict(expert_launch.policy())
    policy["places_taken"] = len(expert_lineage.running(store, args.slug))
    agents = store.agents(args.slug)
    failed = expert_lineage.launch_failures(store, args.slug)
    waits = expert_lineage.launch_waits(store, args.slug)
    if args.json:
        seats = [
            {
                **asdict(row),
                "policy": policy,
                "occupant": occupant(agents, row.id),
                "launch_failure": failed.get(row.id, {}),
                "launch_wait": waits.get(row.id, {}),
            }
            for row in rows
        ]
        print(json.dumps(seats))
        return
    print(
        f"expert cap {policy['cap']} ({policy['cap_source']}), places taken {policy['places_taken']}, "
        f"effort limit {policy['effort_max']} ({policy['effort_source']})"
    )
    for row in rows:
        print(stands(row, occupant(agents, row.id), failed.get(row.id), waits.get(row.id)))
    if not rows:
        print(expert_lineage.NO_RUNNING)


def stands(
    lineage: expert_lineage.Lineage, expert: str, failure: dict[str, Any] | None, wait: dict[str, Any] | None
) -> str:
    """Where one lineage stands, in one line: its state, effort and mission, the expert on its seat while it runs,
    who started it and who ended it, and its last failed launch and what it waits for while no expert is on its
    seat."""
    seat = f", {expert or VACANT}" if lineage.state == expert_lineage.RUNNING else ""
    ended = f", ended by {lineage.ended_by}: {lineage.note}" if lineage.ended_by else ""
    failed = f"; last launch as {failure['agent']} failed: {failure['reason']}" if failure and not expert else ""
    waits = f"; waits: {wait['reason']}" if wait and not expert else ""
    return (
        f"{lineage.id} {lineage.state} at {lineage.effort}{seat}: {lineage.title} "
        f"(started by {lineage.started_by}{ended}{failed}{waits})"
    )


def cmd_stop(store: Any, args: argparse.Namespace) -> None:
    """End a running lineage with a note, for the master or the operator."""
    store.config(args.slug)
    ended = expert_lineage.stop(store, args.slug, args.lineage, _starter(store, args.slug), args.note, now_ms())
    store.clear_handoff(args.slug, ended.id)
    expert_seat.returned(store, args.slug, ended.seat, ended.id, ended.state)
    print(json.dumps(asdict(ended)))
    limits.leave(args.slug, ended.id)


def cmd_cannot(store: Any, args: argparse.Namespace) -> None:
    store.config(args.slug)
    agent = _occupant(store, args.slug)
    ended = expert_lineage.cannot(store, args.slug, agent.task, agent.name, args.note, now_ms())
    expert_seat.close_cannot(store, args.slug, ended)
    limits.leave(args.slug, ended.id)
    print(json.dumps(asdict(ended)))


def cmd_mission(store: Any, args: argparse.Namespace) -> None:
    """Print the line that names a mission and its saved text: an expert's own, or the named one for its starter."""
    store.config(args.slug)
    lineage = expert_lineage.get(store, args.slug, _readable(store, args))
    text = expert_lineage.mission(store, args.slug, lineage)
    print(expert_mission.line(args.slug, text))
    print()
    print(text.rstrip("\n"))


def cmd_complete(store: Any, args: argparse.Namespace) -> None:
    """End the lineage the calling expert works, on a mission proof that passes; a faulty proof changes nothing. Run
    again with the proof the lineage ended on, it finishes whatever a failure cut short after that end."""
    store.config(args.slug)
    agent = _occupant(store, args.slug)
    lineage = expert_lineage.get(store, args.slug, agent.task)
    _, text = _document(args.proof, "mission proof")
    mission = expert_lineage.mission(store, args.slug, lineage)
    found = handoff_expert.proof_problems(text, Resolver(args.slug, store.redis), _merged, args.slug, mission)
    if found:
        raise SwarmError(REFUSED + "".join(f"\n- {fault}" for fault in found))
    at = now_ms()
    kept = expert_lineage.proof(store, args.slug, lineage.id) == text
    ended = lineage if kept else expert_lineage.complete(store, args.slug, lineage.id, agent.name, text, at)
    expert_seat.close(store, args.slug, ended, text)
    print(json.dumps(asdict(ended)))


def cmd_proof(store: Any, args: argparse.Namespace) -> None:
    """Print the mission proof a lineage ended on, for the master or the operator."""
    store.config(args.slug)
    _starter(store, args.slug)
    lineage = expert_lineage.get(store, args.slug, args.lineage)
    text = expert_lineage.proof(store, args.slug, lineage.id)
    if not text:
        raise SwarmError(f"expert lineage {lineage.id} holds no mission proof")
    print(text, end="")


def _document(named: str, what: str) -> tuple[Path, str]:
    """The resolved path and the text of a document an agent names; one that cannot be read is refused by name."""
    path = Path(named).expanduser().resolve()
    try:
        return path, path.read_bytes().decode()
    except OSError as exc:
        raise SwarmError(f"cannot read the {what} {named}: {exc.strerror}") from exc
    except UnicodeDecodeError as exc:
        raise SwarmError(f"cannot read the {what} {named}: it is not UTF-8 text") from exc


def _occupant(store: Any, slug: str) -> Any:
    """The calling expert, by the identity of its own session, while it holds the seat of its lineage; anyone else,
    and anyone who only names it, is refused."""
    name = store.names.resolve(_who().name)
    held = (
        agent
        for agent in store.agents(slug)
        if agent.name == name and agent.lane == expert_launch.LANE and agent.state != "finished"
    )
    agent = next(held, None)
    if agent is None:
        raise SwarmError(ONLY)
    return agent


def _merged(url: str) -> bool:
    """Whether the pull request is merged; one that cannot be read counts as not merged."""
    pull = ledger_events.view(url)
    return pull is not None and pull.state == "MERGED"


def occupant(agents: list[Any], lineage: str) -> str:
    """The name of the expert that holds the lineage's seat now, empty while it has none."""
    held = (a.name for a in agents if a.lane == expert_launch.LANE and a.task == lineage and a.state != "finished")
    return next(held, "")


def lands(store: Any, slug: str, agent: AgentRecord) -> None:
    """Refuse a landing unless the calling session is this expert, it holds the seat of its lineage and that runs."""
    calling = store.names.resolve(_who().name) == agent.name
    if not (
        calling
        and occupant(store.agents(slug), agent.task) == agent.name
        and expert_lineage.goes_on(store, slug, agent)
    ):
        raise SwarmError(LANDS.format(name=agent.name))


def seated(store: Any, slug: str, agent: Any) -> None:
    """Refuse an expert that would leave its seat while its lineage runs, or after it ended on a proof whose
    completion did not finish; anyone else passes."""
    if agent is None or agent.lane != expert_launch.LANE or agent.state == "finished":
        return
    try:
        lineage = expert_lineage.get(store, slug, agent.task)
    except SwarmError:
        return
    if lineage.state == expert_lineage.RUNNING:
        raise SwarmError(SEATED.format(name=agent.name, lineage=lineage.id, slug=slug))
    if lineage.state == expert_lineage.COMPLETE:
        raise SwarmError(expert_lineage.UNFINISHED.format(lineage=lineage.id, slug=slug))


def _who() -> Who:
    return Who.from_env()  # pyright: ignore[reportUnknownMemberType]


def _starter(store: Any, slug: str) -> str:
    cleared: str = clearance.holder(store, slug, _who())  # pyright: ignore[reportUnknownMemberType]
    return cleared


def _readable(store: Any, args: argparse.Namespace) -> str:
    name = store.names.resolve(args.name or _who().name)
    own = next((a.task for a in store.agents(args.slug) if a.name == name and a.lane == expert_launch.LANE), "")
    if own and args.lineage in ("", own):
        return own
    if own:
        raise SwarmError(f"{name} works lineage {own} and reads the mission of no other")
    if not args.lineage:
        raise SwarmError("name the lineage whose mission to print; only an expert has one of its own")
    _starter(store, args.slug)
    return args.lineage
