"""agentihooks swarm <slug> tasks: every task row and freeze record of a swarm as one JSON document."""

import argparse
import json
from typing import Any

from scripts.swarm import ledger_client
from scripts.swarm.store import SwarmError


def command(store: Any, args: argparse.Namespace) -> None:
    """Print the swarm's task rows and freeze and focus records, keyed tasks and freezes."""
    client = ledger_client.LedgerClient()
    print(json.dumps({"tasks": client.tasks(args.slug), "freezes": client.freezes(args.slug)}))


def own_rows(ledger: Any, slug: str, task_id: str) -> list[dict[str, Any]] | None:
    """The task's row as a list, empty when the ledger holds none and None when the ledger cannot be read."""
    try:
        row = ledger.task(slug, task_id)
    except SwarmError:
        return None
    return [row] if row else []
