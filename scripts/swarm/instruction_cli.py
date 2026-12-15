import argparse
import json
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

from hooks.context import quarantine
from scripts.inbox.seats import CANON, SeatError
from scripts.instruction_register import operator_rules
from scripts.instruction_register.cli import safe_reason
from scripts.instruction_register.model import Outcome
from scripts.instruction_register.operator_rules import linked_bundle
from scripts.instruction_register.swarm import fail_fast, reindex_culture
from scripts.swarm.store import MASTER, OPERATOR, RedisStore, SwarmError


def ttl_ms(text: str, operator: bool = False) -> int | None:
    """The --ttl words in milliseconds, None when none were given; above seven days refused unless `operator`."""
    from scripts import ttl

    if not text:
        return None
    try:
        lifetime = ttl.parse_ttl(text)
        ttl.ends_at(0, lifetime, operator=operator)
    except ttl.TtlError as error:
        raise SwarmError(str(error)) from error
    return lifetime


def _ttl_arg(args: argparse.Namespace, operator: bool) -> int | None:
    """The culture write's --ttl in milliseconds, None when the command took none; above seven days refused unless
    `operator`."""
    return ttl_ms(getattr(args, "ttl", "") or "", operator=operator)


def check(store: RedisStore, args: argparse.Namespace) -> None:
    """Print the culture check report for the swarm; any caller may read it."""
    store.config(args.slug)
    print(json.dumps({"swarm": args.slug, **operator_rules.as_json(culture_check(store, args.slug, args.bundle))}))


def culture(store: RedisStore, args: argparse.Namespace, read: Callable[[str, str], str], by: str = "") -> None:
    store.config(args.slug)
    if args.action == "set":
        text = read(args.file, "culture file")
        if refused := quarantine.patch_refusal(text):
            raise SwarmError(refused)
        try:
            operator = by == OPERATOR
            outcomes = store.culture.set(args.slug, text, by=by, ttl_ms=_ttl_arg(args, operator), operator=operator)
        except SeatError as error:
            raise SwarmError(str(error)) from error
        print(json.dumps({"swarm": args.slug, "culture": "set", "failed": failures(outcomes)}))
        return
    if args.action == "add":
        if refused := quarantine.patch_refusal(args.text):
            raise SwarmError(refused)
        failed: list[Outcome] = []
        try:
            operator = by == OPERATOR
            text = store.culture.add(
                args.slug, args.text, failed, by=by, ttl_ms=_ttl_arg(args, operator), operator=operator
            )
        except SeatError as error:
            raise SwarmError(str(error)) from error
        if failed:
            report = {"swarm": args.slug, "culture": "add", "failed": diagnostics(failed)}
            print(json.dumps(report), file=sys.stderr)
    elif args.action == "remove":
        try:
            text = store.culture.remove(args.slug, args.number, by=by)
        except SeatError as error:
            raise SwarmError(str(error)) from error
    else:
        text = store.culture.get(args.slug)
    if not text:
        print(f"swarm {args.slug} has no culture yet; write one with culture set FILE", file=sys.stderr)
    print(text, end="")


def culture_check(store: RedisStore, slug: str, bundle: str) -> operator_rules.Report:
    """The register rules recorded from culture or canon that the live culture and the master seats' canon notes no
    longer hold; it reads the culture, the swarm's learned seat index and each master seat's notes and writes nothing."""
    folder = Path(bundle) if bundle else linked_bundle()
    if folder is None:
        raise SwarmError("culture check needs the linked bundle; install with a bundle or pass --bundle PATH")
    try:
        scoped = operator_rules.recorded(folder)
    except operator_rules.RegisterError as error:
        raise SwarmError(str(error)) from error
    indexed: set[str] = store.memory.redis.smembers(store.memory.learned_index(slug))  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    masters = sorted(
        seat for seat in indexed | {f"{MASTER}@{slug}"} if seat.partition("@")[0].partition("-")[0] == MASTER
    )
    canon = tuple(
        note["text"]
        for seat in masters
        for note in store.memory.learned(seat)
        if note["maturity"] == CANON and "retired" not in note
    )
    return operator_rules.missing(scoped, store.culture.get(slug), canon)


def reindex(store: RedisStore, args: argparse.Namespace) -> None:
    embedder = fail_fast()
    outcomes = list(reindex_culture(store.culture, args.slug, embedder))
    for notes in store.memory.reindex(args.slug, embedder).values():
        outcomes.extend(notes)
    print(
        json.dumps(
            {
                "swarm": args.slug,
                "indexed": sum(outcome.stored for outcome in outcomes),
                "failed": failures(outcomes),
            }
        )
    )


def failures(outcomes: Iterable[Outcome]) -> list[dict[str, str]]:
    return diagnostics(outcome for outcome in outcomes if not outcome.stored)


def diagnostics(outcomes: Iterable[Outcome]) -> list[dict[str, str]]:
    return [
        {
            "ref": outcome.instruction.ref,
            "text": outcome.instruction.text,
            "reason": safe_reason(outcome.reason, outcome.failed_stages),
        }
        for outcome in outcomes
    ]
