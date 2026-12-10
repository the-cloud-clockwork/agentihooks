import argparse
import json

from scripts.inbox.seats import DEFAULT_MATURITY, SeatError
from scripts.instruction_register.model import Outcome
from scripts.swarm.instruction_cli import diagnostics
from scripts.swarm.store import RedisStore, SwarmError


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


def learn(store: RedisStore, address: str, occupant: str, args: argparse.Namespace, at: int) -> None:
    failed: list[Outcome] = []
    try:
        store.memory.learn(address, occupant, args.text, at, args.maturity, failed)
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    result = {"seat": address, "learned": args.text, "maturity": args.maturity}
    print(json.dumps(result | ({"failed": diagnostics(failed)} if failed else {})))


def promote(store: RedisStore, seat: str, by: str, args: argparse.Namespace, at: int) -> None:
    """Raise the learned note the arguments name on the seat and print its seat, number and maturity."""
    try:
        entry = store.memory.promote(seat, args.number, args.maturity, by, args.reason, at)
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    print(json.dumps({"seat": seat, "number": args.number, "maturity": entry["maturity"]}))
