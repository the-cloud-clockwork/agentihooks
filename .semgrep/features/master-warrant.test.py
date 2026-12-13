import argparse
from typing import Any

from scripts.gates import master_warrant


def bare(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-master-warrant
    store.memory.learn("seat", "occupant", args.text, 0, args.maturity, [], warrant="")


def unraised(store: Any, args: argparse.Namespace) -> None:
    master_warrant.held_note(store, args.master, args.text)
    # ruleid: feature-master-warrant
    store.memory.learn("seat", "occupant", args.text, 0, args.maturity, [], warrant="")


def checked(store: Any, args: argparse.Namespace) -> None:
    refused = master_warrant.held_note(store, args.master, args.text)
    if refused:
        raise ValueError(refused)
    try:
        # ok: feature-master-warrant
        store.memory.learn("seat", "occupant", args.text, 0, args.maturity, [], warrant="")
    except KeyError:
        raise
