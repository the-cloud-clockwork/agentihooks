"""agentihooks state-bus: this workstation's state store settings, each in a settings file of its own.

set and show keep the fleet state buckets on the bus. write-both and write-lead do the same for the hive stores written
to both Redis and NATS and for the store that leads them.
"""

import argparse
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from scripts.events import state
from scripts.hive import both_stores

FILE = "state-bus.env"


def listed(value: str) -> str:
    buckets = sorted(state.bus_buckets({state.BUS_BUCKETS_ENV: value}))
    unknown = [bucket for bucket in buckets if bucket not in state.FLEET_BUCKETS]
    if unknown:
        raise ValueError(f"{', '.join(unknown)} is not a fleet state bucket; known: {', '.join(state.FLEET_BUCKETS)}")
    return ",".join(buckets)


def _both(value: str) -> str:
    return ",".join(sorted(both_stores.buckets({both_stores.BOTH_ENV: value})))


def _lead(value: str) -> str:
    return "nats" if both_stores.nats_leads({both_stores.LEAD_ENV: value}) else ""


@dataclass(frozen=True)
class Setting:
    file: str
    name: str
    read: Callable[[str], str]
    about: str

    def path(self, environ: Mapping[str, str] = os.environ) -> Path:
        return Path(environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks") / self.file

    def write(self, value: str) -> str:
        path, line = self.path(), f"{self.name}={self.read(value)}"
        path.parent.mkdir(parents=True, exist_ok=True)
        staged = path.with_name(f"{path.name}.next")
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(f"{line}\n")
        os.replace(staged, path)
        return f"wrote {line} to {path}; processes started from now on read it"

    def show(self) -> str:
        path = self.path()
        return path.read_text().strip() if path.is_file() else f"{self.name}="


BUCKETS = Setting(
    FILE, state.BUS_BUCKETS_ENV, listed, "the comma separated bucket list; an empty list keeps every bucket on Redis"
)
HIVE_STORES = {
    "write-both": Setting(
        "hive-write-both.env",
        both_stores.BOTH_ENV,
        _both,
        "the comma separated hive stores written to both Redis and NATS; empty writes one store",
    ),
    "write-lead": Setting(
        "hive-write-lead.env",
        both_stores.LEAD_ENV,
        _lead,
        "nats to let NATS lead the stores written to both; empty lets Redis lead",
    ),
}


def _commands(
    parser: argparse.ArgumentParser, setting: Setting
) -> "argparse._SubParsersAction[argparse.ArgumentParser]":
    parser.set_defaults(setting=setting)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("set", help=f"Write {setting.about}").add_argument("value", nargs="?", default="")
    commands.add_parser("show", help="Print what this workstation's settings file holds")
    return commands


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks state-bus", description=__doc__)
    commands = _commands(parser, BUCKETS)
    for name, setting in HIVE_STORES.items():
        _commands(commands.add_parser(name, help=f"Set or show {setting.about}"), setting)
    args = parser.parse_args(argv)
    setting: Setting = args.setting
    try:
        print(setting.show() if args.command == "show" else setting.write(args.value))
    except ValueError as exc:
        print(f"state-bus: {exc}", file=sys.stderr)
        return 2
    return 0
