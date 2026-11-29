import argparse
import json

from scripts.instruction_register.swarm import reindex_culture
from scripts.swarm.store import RedisStore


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
