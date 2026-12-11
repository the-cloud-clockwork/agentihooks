import argparse
import json
import sys
from collections.abc import Callable, Iterable

from hooks.context import quarantine
from scripts.inbox.seats import SeatError
from scripts.instruction_register.cli import safe_reason
from scripts.instruction_register.model import Outcome
from scripts.instruction_register.swarm import fail_fast, reindex_culture
from scripts.swarm.store import RedisStore, SwarmError


def culture(store: RedisStore, args: argparse.Namespace, read: Callable[[str, str], str], by: str = "") -> None:
    store.config(args.slug)
    if args.action == "set":
        text = read(args.file, "culture file")
        if refused := quarantine.patch_refusal(text):
            raise SwarmError(refused)
        outcomes = store.culture.set(args.slug, text, by=by)
        print(json.dumps({"swarm": args.slug, "culture": "set", "failed": failures(outcomes)}))
        return
    if args.action == "add":
        if refused := quarantine.patch_refusal(args.text):
            raise SwarmError(refused)
        failed: list[Outcome] = []
        try:
            text = store.culture.add(args.slug, args.text, failed, by=by)
        except SeatError as error:
            raise SwarmError(str(error)) from error
        if failed:
            report = {"swarm": args.slug, "culture": "add", "failed": diagnostics(failed)}
            print(json.dumps(report), file=sys.stderr)
    else:
        text = store.culture.get(args.slug)
    if not text:
        print(f"swarm {args.slug} has no culture yet; write one with culture set FILE", file=sys.stderr)
    print(text, end="")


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
