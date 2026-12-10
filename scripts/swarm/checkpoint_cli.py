import argparse
import json
from dataclasses import dataclass
from typing import Any

from scripts.inbox.seats import CheckpointFields, SeatError, seat_address
from scripts.swarm import checkpoint_diff
from scripts.swarm.store import MASTER, RedisStore, SwarmError


@dataclass(frozen=True)
class Resolution:
    by: str
    evidence: str
    at: int
    linked: int


def parse_pair(raw: str, second: str) -> dict[str, str]:
    text, _, extra = raw.partition("|")
    if not text.strip():
        raise SwarmError(f"{raw!r} needs TEXT|{second.upper()}")
    return {"text": text.strip(), second: extra.strip()}


def fields(args: argparse.Namespace) -> CheckpointFields:
    return CheckpointFields(
        decisions=list(args.decision),
        reversed_decisions=list(args.reverse_decision),
        resolved=[parse_pair(raw, "evidence") for raw in args.resolved],
        open_items=[parse_pair(raw, "owner") for raw in args.open_items],
        next_actions=list(args.next),
    )


def add(store: RedisStore, address: str, occupant: str, args: argparse.Namespace, at: int) -> None:
    try:
        number = store.memory.add_checkpoint(address, occupant, at, args.asked, fields(args))
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    print(json.dumps({"seat": address, "number": number}))


def update(store: RedisStore, address: str, number: int, occupant: str, args: argparse.Namespace, at: int) -> None:
    try:
        store.memory.update_checkpoint(address, number, occupant, at, fields(args))
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    print(json.dumps({"seat": address, "number": number, "updated": True}))


def resolve(store: RedisStore, address: str, number: int, item: int, resolution: Resolution) -> None:
    try:
        entry = store.memory.resolve_checkpoint_item(
            address, number, item, resolution.by, resolution.evidence, resolution.at, resolution.linked
        )
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    print(json.dumps({"seat": address, "number": number, "item": item, "resolved": entry["resolved"]}))


def listing(store: RedisStore, address: str) -> None:
    checkpoints = store.memory.checkpoints(address)
    for position, entry in reversed(list(enumerate(checkpoints, 1))):
        print(f"{address}\t{position}\t{entry['at']}\t{entry['asked']}")


def show(store: RedisStore, address: str, number: int | None, since: int | None) -> None:
    checkpoints = store.memory.checkpoints(address)
    if not checkpoints:
        raise SwarmError(f"seat {address} has no checkpoint")
    shown = number if number else len(checkpoints)
    if not 1 <= shown <= len(checkpoints):
        raise SwarmError(f"seat {address} has no checkpoint {shown}")
    baseline = since if since is not None else shown - 1
    if baseline and not 1 <= baseline <= len(checkpoints):
        raise SwarmError(f"seat {address} has no checkpoint {baseline}")
    earlier: dict[str, Any] = checkpoints[baseline - 1] if baseline else checkpoint_diff.EMPTY
    later = checkpoints[shown - 1]
    result = {
        "seat": address,
        "number": shown,
        "since": baseline,
        "at": later["at"],
        "asked": later["asked"],
        "next": later["next"],
        **checkpoint_diff.diff(earlier, later),
    }
    print(json.dumps(result))


def cmd_checkpoint(store: RedisStore, args: argparse.Namespace) -> None:
    from scripts.swarm.cli import _master_or_operator, now_ms

    seat = seat_address(args.slug, MASTER)
    if args.action == "list":
        store.config(args.slug)
        listing(store, seat)
        return
    if args.action == "show":
        store.config(args.slug)
        show(store, seat, args.number or None, args.since)
        return
    by = _master_or_operator(store, args, "only the master or the operator keeps checkpoints")
    if args.action == "add":
        add(store, seat, by, args, now_ms())
    elif args.action == "update":
        update(store, seat, args.number, by, args, now_ms())
    elif args.action == "resolve":
        resolution = Resolution(by, args.evidence, now_ms(), args.linked)
        resolve(store, seat, args.number, args.item, resolution)
