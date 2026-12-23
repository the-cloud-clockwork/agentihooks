import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, cast

from scripts.swarm_ledger.ledger import resource

COLLECTIONS = ("tasks", "freezes", "plans", "phases", "followups", "alerts")
DISPATCHER = "dispatcher"
READERS = 8


def _block_note(slug: str, task: dict[str, Any]) -> str:
    """The newest comment on a task that an agent wrote: `swarm block` leaves its reason there."""
    rows = cast(list[dict[str, Any]], resource(slug, f"tasks/{task['id']}/comments", collection=True))
    return next((row["text"] for row in reversed(rows) if row.get("by") != DISPATCHER), "")


def read(slug: str) -> dict[str, list[dict[str, Any]]]:
    """Every collection, with block_note on each blocked task of an open phase."""
    found = {name: cast(list[dict[str, Any]], resource(slug, name, collection=True)) for name in COLLECTIONS}
    open_phases = {phase["id"] for phase in found["phases"] if not phase.get("done")}
    held = [task for task in found["tasks"] if task.get("state") == "blocked" and task.get("phase") in open_phases]
    with ThreadPoolExecutor(READERS) as pool:
        notes = pool.map(partial(_block_note, slug), held)
        for task, note in zip(held, notes):
            task["block_note"] = note
    return found


def main(argv: list[str]) -> int:
    """Print the swarm's progress email collections as JSON, read with this interpreter."""
    parser = argparse.ArgumentParser(prog="agentihooks progress-data")
    parser.add_argument("slug")
    print(json.dumps(read(parser.parse_args(argv).slug)))
    return 0
