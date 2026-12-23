"""The options that end sooner what a one time command gave a 7 day life at a known time."""

import argparse
import datetime
from dataclasses import dataclass

LIFE_S = 7 * 86400
LEAST_S = 60


@dataclass(frozen=True)
class Sooner:
    first_ms: int
    last_ms: int
    end_in_s: int

    def holds(self, ends_ms: int) -> bool:
        """Whether a key that ends at ends_ms was given its 7 days in the named time."""
        return self.first_ms <= ends_ms - LIFE_S * 1000 < self.last_ms


def _ms(text: str) -> int:
    at = datetime.datetime.fromisoformat(text)
    if at.tzinfo is None:
        raise argparse.ArgumentTypeError(f"{text} names no time zone; end it with Z for UTC")
    return int(at.timestamp() * 1000)


def add_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--given",
        nargs=2,
        type=_ms,
        metavar=("FROM", "TO"),
        help="with --end-in: only what was given its 7 days from FROM until before TO, as 2026-12-22T14:28Z",
    )
    parser.add_argument(
        "--end-in", type=int, metavar="SECONDS", help=f"end it that soon instead, {LEAST_S} seconds or more"
    )


def chosen(parser: argparse.ArgumentParser, args: argparse.Namespace) -> Sooner | None:
    if args.given is None and args.end_in is None:
        return None
    if args.given is None or args.end_in is None:
        parser.error("--given and --end-in go together")
    first, last = args.given
    if first >= last:
        parser.error("--given takes the earlier time first")
    if not LEAST_S <= args.end_in < LIFE_S:
        parser.error(f"--end-in takes {LEAST_S} seconds or more and less than 7 days")
    return Sooner(first, last, args.end_in)
