import argparse
import json
from typing import Any

from scripts.inbox import note_age, warrant
from scripts.inbox.seats import DEFAULT_MATURITY, SeatError
from scripts.instruction_register.model import Outcome
from scripts.swarm.instruction_cli import diagnostics
from scripts.swarm.store import RedisStore, SwarmError

ONE_LINE = "a learned note is one line: write it with no tab and no line break"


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


def _warrant(maturity: str, given: str) -> str:
    """The given warrant, cleaned, refused when a note of this maturity does not take it."""
    held = warrant.clean(given)
    if refused := warrant.refusal(maturity, held):
        raise SwarmError(refused)
    return held


def learn(store: RedisStore, address: str, occupant: str, args: argparse.Namespace, at: int, given: str = "") -> None:
    """Write the note the arguments name to the seat with the given warrant and print what was written."""
    failed: list[Outcome] = []
    if any(mark in args.text for mark in ("\t", "\r", "\n")):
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
    aged, held = note_age.age(note, now), note.get("warrant", "")
    return "\t".join(str(field) for field in (note["seat"], note["number"], note["maturity"], aged, note["text"], held))


def listing(notes: list[dict[str, Any]], now: int) -> None:
    """Print the listing line of each note."""
    for note in notes:
        print(row(note, now))
