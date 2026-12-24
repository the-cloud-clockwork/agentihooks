import argparse
import json
from typing import Any

from scripts import ttl
from scripts.inbox import note_age, warrant
from scripts.inbox.seats import DEFAULT_MATURITY, SeatError, is_seat, seat_address
from scripts.instruction_register.model import Outcome
from scripts.swarm.instruction_cli import diagnostics
from scripts.swarm.store import RedisStore, SwarmError

ONE_LINE = "a learned note is one line: write it with no tab and no line break"
UNLISTED = "learned notes left out of the listing, each holds a tab or a line break: {notes}; retire each one"
UNLISTED_RETIRED = "retired notes left out of the listing, each holds a tab or a line break: {notes}"
ONLY_MASTER_DEMOTE = "only the master or the operator demotes a learned note"
ONLY_MASTER_RENEW = "only the master or the operator renews a canon note"
UNRECORDED = "the quote is not in the operator's recorded words: quote at least three of them as he typed them"
RETIRED_LISTS = "learned --retired lists the retired notes: it takes no note and no --prune"


def prune(store: RedisStore, args: argparse.Namespace, at: int) -> None:
    if args.text:
        raise SwarmError("learned --prune does not take a note")
    if args.all or args.maturity != DEFAULT_MATURITY:
        raise SwarmError("learned --prune does not take --all or a non default --maturity")
    try:
        counts = store.memory.prune(args.slug, at)
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    print(json.dumps({"retired": counts}))


def _unbroken(text: str, tabs: int) -> bool:
    """Whether the text is one line by `str.splitlines` that holds exactly this many tabs."""
    return text.count("\t") == tabs and text.splitlines() == [text]


def _warrant(maturity: str, given: str) -> str:
    """The given warrant, cleaned, refused when a note of this maturity does not take it."""
    held = warrant.clean(given)
    if refused := warrant.refusal(maturity, held):
        raise SwarmError(refused)
    return held


def learn(
    store: RedisStore,
    address: str,
    occupant: str,
    args: argparse.Namespace,
    at: int,
    given: str = "",
) -> None:
    """Write the note the arguments name to the seat with the given warrant and print what was written."""
    failed: list[Outcome] = []
    if not _unbroken(args.text, 0):
        raise SwarmError(ONE_LINE)
    held = _warrant(args.maturity, given)
    try:
        store.memory.learn(address, occupant, args.text, at, args.maturity, failed, warrant=held)
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    result = {"seat": address, "learned": args.text, "maturity": args.maturity} | ({"warrant": held} if held else {})
    print(json.dumps(result | ({"failed": diagnostics(failed)} if failed else {})))


def promote(store: RedisStore, seat: str, by: str, args: argparse.Namespace, at: int) -> None:
    """Raise the learned note the arguments name on the seat and print its seat, number, maturity and warrant."""
    held = _warrant(args.maturity, args.warrant)
    try:
        entry = store.memory.promote(seat, args.number, args.maturity, by, args.reason, at, warrant=held)
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    result = {"seat": seat, "number": args.number, "maturity": entry["maturity"]}
    print(json.dumps(result | ({"warrant": held} if held else {})))


def address(slug: str, seat: str) -> str:
    """The address of the named seat of the swarm, refused when the name is a seat of another swarm."""
    found = seat if is_seat(seat) else seat_address(slug, seat)
    if not found.endswith(f"@{slug}"):
        raise SwarmError(f"{seat} is not a seat of swarm {slug}")
    return found


def demote(store: RedisStore, seat: str, by: str, args: argparse.Namespace, at: int) -> None:
    """Lower the learned note the arguments name on the seat and print its seat, its number and the step recorded:
    from, to, who, why, when and the warrant the note lost."""
    try:
        entry = store.memory.demote(seat, args.number, args.maturity, by, args.reason, at)
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    print(json.dumps({"seat": seat, "number": args.number} | entry["demotions"][-1]))


def retire(store: RedisStore, seat: str, by: str, args: argparse.Namespace, at: int) -> None:
    """Retire the learned note the arguments name on the seat and print its seat, its number and the successor it
    names, when it names one."""
    try:
        store.memory.retire(seat, args.number, by, args.reason, at, successor=args.successor)
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    result = {"seat": seat, "number": args.number, "retired": True}
    print(json.dumps(result | ({} if args.successor is None else {"successor": args.successor})))


def _forced(by: str, quote: str) -> str:
    """The operator's words behind a longer end: the operator's own quote, or a master's quote as his recorded words
    hold it."""
    from scripts.swarm_ledger import ledger_relay

    held = warrant.clean(quote)
    if not held or by == "operator":
        return held
    if words := ledger_relay.verified(by, held):
        return words
    raise SwarmError(UNRECORDED)


def renew(store: RedisStore, seat: str, by: str, args: argparse.Namespace, at: int) -> None:
    """Give the canon note the arguments name on the seat a new end and print its seat, its number and that end."""
    try:
        length = ttl.parse_ttl(args.ttl) if args.ttl else None
        words = _forced(by, args.quote)
        entry = store.memory.renew(seat, args.number, by, args.reason, at, ttl_ms=length, forced=words)
    except (SeatError, ttl.TtlError) as exc:
        raise SwarmError(str(exc)) from exc
    print(json.dumps({"seat": seat, "number": args.number, "ends": ttl.iso(ttl.standing_end(entry))}))


def cmd_renew(store: RedisStore, args: argparse.Namespace) -> None:
    from scripts.swarm.cli import MASTER_LANES, _master_or_operator, now_ms

    name = _master_or_operator(store, args, ONLY_MASTER_RENEW, MASTER_LANES)
    renew(store, address(args.slug, args.seat), name, args, now_ms())


def row(note: dict[str, Any], now: int) -> str:
    """One listing line of a note: its seat, number, maturity, age, text and warrant, tab separated."""
    fields = (note["seat"], note["number"], note["maturity"], note_age.age(note, now), note["text"], warrant.held(note))
    return "\t".join(str(field) for field in fields)


def retired_row(note: dict[str, Any]) -> str:
    """One listing line of a retired note: its seat, number, maturity, who retired it, why, its successor and its
    text, tab separated, the reason with its whitespace collapsed and the successor empty when it names none."""
    record = note["retired"]
    why, successor = warrant.clean(record["reason"]), record.get("successor", "")
    fields = (note["seat"], note["number"], note["maturity"], record["by"], why, successor, note["text"])
    return "\t".join(str(field) for field in fields)


def listing(notes: list[dict[str, Any]], now: int, retired: bool = False) -> None:
    """Print the listing line of each note that fills one line of its columns, six for a live note and seven for a
    retired one, then refuse the rest by seat and number."""
    tabs, refusal = (6, UNLISTED_RETIRED) if retired else (5, UNLISTED)
    unlisted: list[str] = []
    for note in notes:
        line = retired_row(note) if retired else row(note, now)
        if _unbroken(line, tabs):
            print(line)
        else:
            unlisted.append(f"{note['seat']} {note['number']}")
    if unlisted:
        raise SwarmError(refusal.format(notes=", ".join(unlisted)))
