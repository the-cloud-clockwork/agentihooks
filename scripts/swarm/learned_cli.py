import argparse
import json

from scripts.inbox.seats import DEFAULT_MATURITY, SeatError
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
    try:
        store.memory.learn(address, occupant, args.text, at, args.maturity)
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    print(json.dumps({"seat": address, "learned": args.text, "maturity": args.maturity}))
