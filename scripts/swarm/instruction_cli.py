import argparse
import json
import sys
from collections.abc import Callable

from hooks.context import quarantine
from scripts.inbox.seats import SeatError
from scripts.instruction_register.swarm import reindex_culture
from scripts.swarm.store import RedisStore, SwarmError


def culture(store: RedisStore, args: argparse.Namespace, read: Callable[[str, str], str]) -> None:
    store.config(args.slug)
    if args.action == "set":
        text = read(args.file, "culture file")
        if refused := quarantine.patch_refusal(text):
            raise SwarmError(refused)
        store.culture.set(args.slug, text)
        print(json.dumps({"swarm": args.slug, "culture": "set"}))
        return
    if args.action == "add":
        if refused := quarantine.patch_refusal(args.text):
            raise SwarmError(refused)
        try:
            text = store.culture.add(args.slug, args.text)
        except SeatError as error:
            raise SwarmError(str(error)) from error
    else:
        text = store.culture.get(args.slug)
    if not text:
        print(f"swarm {args.slug} has no culture yet; write one with culture set FILE", file=sys.stderr)
    print(text, end="")


def reindex(store: RedisStore, args: argparse.Namespace) -> None:
    store.config(args.slug)
    outcomes = list(reindex_culture(store.culture, args.slug))
    for notes in store.memory.reindex(args.slug).values():
        outcomes.extend(notes)
    print(
        json.dumps(
            {
                "swarm": args.slug,
                "indexed": sum(outcome.stored for outcome in outcomes),
                "failed": [outcome.reason for outcome in outcomes if not outcome.stored],
            }
        )
    )
