import argparse
import json
from typing import Any, cast

from scripts.swarm_ledger.ledger import resource

COLLECTIONS = ("tasks", "freezes", "plans", "phases", "followups", "alerts")


def read(slug: str) -> dict[str, list[dict[str, Any]]]:
    return {name: cast(list[dict[str, Any]], resource(slug, name, collection=True)) for name in COLLECTIONS}


def main(argv: list[str]) -> int:
    """Print the swarm's progress email collections as JSON, read with this interpreter."""
    parser = argparse.ArgumentParser(
        prog="agentihooks progress-data", description="Print a swarm's progress email ledger collections as JSON."
    )
    parser.add_argument("slug")
    print(json.dumps(read(parser.parse_args(argv).slug)))
    return 0
