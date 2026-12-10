import argparse
import json
from typing import Any

from scripts.inbox import note_age, warrant
from scripts.inbox.seats import DEFAULT_MATURITY, SeatError
from scripts.instruction_register.model import Outcome
from scripts.swarm.instruction_cli import diagnostics
from scripts.swarm.store import RedisStore, SwarmError

ONE_LINE = "a learned note is one line: write it with no tab and no line break"
UNLISTED = "learned notes left out of the listing, each holds a tab or a line break: {notes}; retire each one"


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


def learn(store: RedisStore, address: str, occupant: str, args: argparse.Namespace, at: int, given: str = "") -> None:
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


def row(note: dict[str, Any], now: int) -> str:
    """One listing line of a note: its seat, number, maturity, age, text and warrant, tab separated."""
    fields = (note["seat"], note["number"], note["maturity"], note_age.age(note, now), note["text"], warrant.held(note))
    return "\t".join(str(field) for field in fields)


def listing(notes: list[dict[str, Any]], now: int) -> None:
    """Print the listing line of each note that fills one line of six columns, then refuse the rest by seat and number."""
    unlisted: list[str] = []
    for note in notes:
        line = row(note, now)
        if _unbroken(line, 5):
            print(line)
        else:
            unlisted.append(f"{note['seat']} {note['number']}")
    if unlisted:
        raise SwarmError(UNLISTED.format(notes=", ".join(unlisted)))
