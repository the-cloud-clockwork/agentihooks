import argparse
from typing import Any


def _warrant(args: argparse.Namespace) -> str:
    return args.warrant


def bare(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-canon-warrant
    store.memory.learn("seat", "occupant", args.text, 0, args.maturity, [])
    # ruleid: feature-canon-warrant
    store.memory.promote("seat", args.number, args.maturity, "by", args.reason, 0)


def unrefused(store: Any, args: argparse.Namespace) -> None:
    held = args.warrant
    # ruleid: feature-canon-warrant
    store.memory.learn("seat", "occupant", args.text, 0, args.maturity, [], warrant=held)


def unpassed(store: Any, args: argparse.Namespace) -> None:
    held = _warrant(args)
    # ruleid: feature-canon-warrant
    store.memory.promote("seat", args.number, args.maturity, held, args.reason, 0)


def refused(store: Any, args: argparse.Namespace) -> None:
    held = _warrant(args)
    try:
        # ok: feature-canon-warrant
        store.memory.learn("seat", "occupant", args.text, 0, args.maturity, [], warrant=held)
        # ok: feature-canon-warrant
        store.memory.promote("seat", args.number, args.maturity, "by", args.reason, 0, warrant=held)
    except ValueError:
        raise
