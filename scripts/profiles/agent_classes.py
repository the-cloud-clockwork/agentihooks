"""Lists the class of every profile and agent package in a checkout and fails on one that declares none."""

import argparse
import sys
from pathlib import Path

from hooks.context import agent_class

PLACES = ("profiles/**/profile.yml", "agents/*/package/command.yml")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "checkout", type=Path, nargs="?", default=Path(), help="Checkout to read (default: this folder)"
    )


def main(args: argparse.Namespace) -> int:
    root: Path = args.checkout
    manifests = sorted(path for place in PLACES for path in root.glob(place))
    if not manifests:
        print(f"ERROR: {root} holds no profile and no agent package", file=sys.stderr)
        return 1
    faults = {manifest: agent_class.problem(manifest) for manifest in manifests}
    for manifest, fault in faults.items():
        name = manifest.relative_to(root)
        if fault:
            print(f"ERROR: {name}: {fault}", file=sys.stderr)
        else:
            print(f"{agent_class.declared(manifest) or 'overlay'}  {name}")
    return int(any(faults.values()))
