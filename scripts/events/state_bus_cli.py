"""agentihooks state-bus: the workstation's list of fleet state buckets on the bus, in its own settings file."""

import argparse
import os
import sys
from collections.abc import Mapping
from pathlib import Path

from scripts.events import state

FILE = "state-bus.env"


def settings_file(environ: Mapping[str, str] = os.environ) -> Path:
    return Path(environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks") / FILE


def listed(value: str) -> list[str]:
    buckets = sorted(state.bus_buckets({state.BUS_BUCKETS_ENV: value}))
    unknown = [bucket for bucket in buckets if bucket not in state.FLEET_BUCKETS]
    if unknown:
        raise ValueError(f"{', '.join(unknown)} is not a fleet state bucket; known: {', '.join(state.FLEET_BUCKETS)}")
    return buckets


def write(path: Path, buckets: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(f"{path.name}.next")
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(f"{state.BUS_BUCKETS_ENV}={','.join(buckets)}\n")
    os.replace(staged, path)
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks state-bus", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    chosen = commands.add_parser(
        "set", help="Write the comma separated bucket list; an empty list keeps every bucket on Redis"
    )
    chosen.add_argument("buckets", nargs="?", default="")
    commands.add_parser("show", help="Print the bucket list this workstation's settings file holds")
    args = parser.parse_args(argv)
    path = settings_file()
    if args.command == "show":
        found = path.read_text().strip() if path.is_file() else f"{state.BUS_BUCKETS_ENV}="
        print(found)
        return 0
    try:
        buckets = listed(args.buckets)
    except ValueError as exc:
        print(f"state-bus: {exc}", file=sys.stderr)
        return 2
    write(path, buckets)
    print(f"wrote {state.BUS_BUCKETS_ENV}={','.join(buckets)} to {path}; processes started from now on read it")
    return 0
