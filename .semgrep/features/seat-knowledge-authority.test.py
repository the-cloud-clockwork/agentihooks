import argparse
from typing import Any

from scripts.swarm import instruction_cli, learned_cli

CANON = "canon"
MASTER_LANES = frozenset({"master", "slave"})


class SwarmError(Exception):
    """The refusal a command raises."""


def _master_or_operator(store: Any, args: argparse.Namespace, message: str) -> str:
    return args.name


def open_retire(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-seat-knowledge-authority
    store.memory.retire(args.seat, args.number, args.name, args.reason, 0)


def held_retire(store: Any, args: argparse.Namespace) -> None:
    name = _master_or_operator(store, args, "refused")
    # ok: feature-seat-knowledge-authority
    store.memory.retire(args.seat, args.number, name, args.reason, 0)


def open_command_retire(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-seat-knowledge-authority
    learned_cli.retire(store, args.seat, args.name, args, 0)


def held_command_retire(store: Any, args: argparse.Namespace) -> None:
    name = _master_or_operator(store, args, "refused")
    # ok: feature-seat-knowledge-authority
    learned_cli.retire(store, args.seat, name, args, 0)


def open_demote(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-seat-knowledge-authority
    learned_cli.demote(store, args.seat, args.name, args, 0)


def held_demote(store: Any, args: argparse.Namespace) -> None:
    name = _master_or_operator(store, args, "refused")
    # ok: feature-seat-knowledge-authority
    learned_cli.demote(store, args.seat, name, args, 0)


def open_store_demote(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-seat-knowledge-authority
    store.memory.demote(args.seat, args.number, args.maturity, args.name, args.reason, 0)


def held_store_demote(store: Any, args: argparse.Namespace) -> None:
    name = _master_or_operator(store, args, "refused")
    # ok: feature-seat-knowledge-authority
    store.memory.demote(args.seat, args.number, args.maturity, name, args.reason, 0)


def open_promote(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-seat-knowledge-authority
    learned_cli.promote(store, args.seat, args.name, args, 0)


def held_promote(store: Any, args: argparse.Namespace) -> None:
    canon = args.maturity == CANON
    name = _master_or_operator(store, args, "refused") if canon else args.name
    # ok: feature-seat-knowledge-authority
    learned_cli.promote(store, args.seat, name, args, 0)


def below_canon_promote(store: Any, args: argparse.Namespace) -> None:
    canon = args.maturity != CANON
    name = _master_or_operator(store, args, "refused") if canon else args.name
    # ruleid: feature-seat-knowledge-authority
    learned_cli.promote(store, args.seat, name, args, 0)


def warranted_promote(store: Any, args: argparse.Namespace) -> None:
    name = _master_or_operator(store, args, "refused") if args.warrant else args.name
    # ruleid: feature-seat-knowledge-authority
    learned_cli.promote(store, args.seat, name, args, 0)


def open_store_promote(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-seat-knowledge-authority
    store.memory.promote(args.seat, args.number, args.maturity, args.name, args.reason, 0)


def held_store_promote(store: Any, args: argparse.Namespace) -> None:
    canon = args.maturity == CANON
    name = _master_or_operator(store, args, "refused") if canon else args.name
    # ok: feature-seat-knowledge-authority
    store.memory.promote(args.seat, args.number, args.maturity, name, args.reason, 0)


def open_culture(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-seat-knowledge-authority
    instruction_cli.culture(store, args, open, "")


def dropped_name_culture(store: Any, args: argparse.Namespace) -> None:
    if args.action != "show":
        _master_or_operator(store, args, "refused")
    # ruleid: feature-seat-knowledge-authority
    instruction_cli.culture(store, args, open, "")


def held_culture(store: Any, args: argparse.Namespace) -> None:
    by = "" if args.action == "show" else _master_or_operator(store, args, "refused")
    # ok: feature-seat-knowledge-authority
    instruction_cli.culture(store, args, open, by)


def show_only_culture(store: Any, args: argparse.Namespace) -> None:
    by = _master_or_operator(store, args, "refused") if args.action == "show" else ""
    # ruleid: feature-seat-knowledge-authority
    instruction_cli.culture(store, args, open, by)


def add_only_culture(store: Any, args: argparse.Namespace) -> None:
    by = "" if args.action != "add" else _master_or_operator(store, args, "refused")
    # ruleid: feature-seat-knowledge-authority
    instruction_cli.culture(store, args, open, by)


def open_store_culture(store: Any, args: argparse.Namespace) -> None:
    # ruleid: feature-seat-knowledge-authority
    store.culture.add(args.slug, args.text)
    # ruleid: feature-seat-knowledge-authority
    store.culture.set(args.slug, args.text)


def held_store_culture(store: Any, args: argparse.Namespace) -> None:
    by = "" if args.action == "show" else _master_or_operator(store, args, "refused")
    # ok: feature-seat-knowledge-authority
    store.culture.add(args.slug, args.text, by=by)
    # ok: feature-seat-knowledge-authority
    store.culture.set(args.slug, args.text, by=by)


def open_learn(store: Any, args: argparse.Namespace, agent: Any) -> None:
    # ruleid: feature-seat-knowledge-authority
    learned_cli.learn(store, agent.seat, agent.name, args, 0, args.warrant)


def held_learn(store: Any, args: argparse.Namespace, agent: Any) -> None:
    if args.maturity == CANON and agent.lane not in MASTER_LANES:
        raise SwarmError("refused")
    # ok: feature-seat-knowledge-authority
    learned_cli.learn(store, agent.seat, agent.name, args, 0, args.warrant)


def master_refused_learn(store: Any, args: argparse.Namespace, agent: Any) -> None:
    if args.maturity == CANON and agent.lane in MASTER_LANES:
        raise SwarmError("refused")
    # ruleid: feature-seat-knowledge-authority
    learned_cli.learn(store, agent.seat, agent.name, args, 0, args.warrant)


def below_canon_refused_learn(store: Any, args: argparse.Namespace, agent: Any) -> None:
    if args.maturity != CANON and agent.lane not in MASTER_LANES:
        raise SwarmError("refused")
    # ruleid: feature-seat-knowledge-authority
    learned_cli.learn(store, agent.seat, agent.name, args, 0, args.warrant)


def open_store_learn(store: Any, args: argparse.Namespace, agent: Any) -> None:
    # ruleid: feature-seat-knowledge-authority
    store.memory.learn(agent.seat, agent.name, args.text, 0, args.maturity, [], warrant=args.warrant)


def held_store_learn(store: Any, args: argparse.Namespace, agent: Any) -> None:
    if args.maturity == CANON and agent.lane not in MASTER_LANES:
        raise SwarmError("refused")
    # ok: feature-seat-knowledge-authority
    store.memory.learn(agent.seat, agent.name, args.text, 0, args.maturity, [], warrant=args.warrant)
