import argparse
from typing import Any

from scripts.swarm import instruction_cli, learned_cli


def _master_or_operator(store: Any, args: argparse.Namespace, message: str) -> str:
    return args.name


def open_retire(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-seat-knowledge-authority
    store.memory.retire(args.seat, args.number, args.name, args.reason, 0)


def held_retire(store: Any, args: argparse.Namespace) -> None:
    name = _master_or_operator(store, args, "refused")
    # ok: feature-seat-knowledge-authority
    store.memory.retire(args.seat, args.number, name, args.reason, 0)


def open_promote(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-seat-knowledge-authority
    learned_cli.promote(store, args.seat, args.name, args, 0)


def held_promote(store: Any, args: argparse.Namespace) -> None:
    canon = args.maturity == "canon"
    name = _master_or_operator(store, args, "refused") if canon else args.name
    # ok: feature-seat-knowledge-authority
    learned_cli.promote(store, args.seat, name, args, 0)


def open_culture(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-seat-knowledge-authority
    instruction_cli.culture(store, args, open)


def held_culture(store: Any, args: argparse.Namespace) -> None:
    if args.action != "show":
        _master_or_operator(store, args, "refused")
    # ok: feature-seat-knowledge-authority
    instruction_cli.culture(store, args, open)
