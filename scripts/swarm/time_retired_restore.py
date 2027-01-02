"""One time restore of the learned notes a swarm retired for running past a time to live that no longer exists:
the operator's order of 2 January 2027 holds that only enforcements keep one. It finds every note of one swarm
still retired with its record's `by` reading the bygone time to live marker. Every canon note among them comes
back, except one --replaced names, which stays retired with its record rewritten to the caller and the reason
given. Below canon, the newest notes come back first for as many places as the seat's count limit has free right
now, counting the seat's current live notes below canon; one that finds no room stays retired too, its record
rewritten to say the cap left it out. It prints one line per note (seat, number, maturity, restore, left or
replaced) and a last line with the counts: canon restored, canon left as replaced, others restored, others left
for the count limit. It writes nothing without --apply, and with it writes in batches of --batch (default 50),
pausing --pause seconds (default 2.0) after each batch. Run as python -m scripts.swarm.time_retired_restore SLUG."""

import argparse
import json
import os
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from time import sleep, time
from typing import Any

from scripts.gates import Who
from scripts.inbox.seats import CANON, TTL, SeatError, SeatMemory
from scripts.instruction_register import note_index_job
from scripts.swarm import clearance, store
from scripts.swarm.store import SwarmError

REASON = "retired by time alone; only enforcements have a time to live, order of 2 January 2027"
CAP_REASON = "retired by a time to live that no longer exists; the seat's count limit leaves it no room now"
ONLY = "only the operator or the master of the swarm restores learned notes"
REPLACED_USAGE = "--replaced needs SEAT:NUMBER=WHY, not {raw!r}"
UNKNOWN_REPLACED = "--replaced names a note not retired by a time to live that no longer exists: {targets}"
DEFAULT_BATCH = 50
DEFAULT_PAUSE = 2.0


@dataclass(frozen=True)
class TimeRetired:
    """A note the tick once retired for running past a time to live that no longer exists, with its retired
    record."""

    note: dict[str, Any]
    retired: dict[str, Any]


def time_retired(memory: SeatMemory, slug: str) -> list[TimeRetired]:
    """Every retired note of the swarm whose retired record still names the bygone time to live as what retired
    it."""
    return [
        TimeRetired(note, note["retired"])
        for note in memory.scoped(slug, "", all_seats=True, retired=True)
        if note["retired"].get("by") == TTL
    ]


def decide(
    memory: SeatMemory, found: list[TimeRetired], replaced: dict[tuple[str, int], str]
) -> list[tuple[TimeRetired, str]]:
    """Every found note paired with its verdict: replaced (the one `replaced` names for its seat, left retired
    with a rewritten reason), restore, or left (no room left under the seat's count limit). Canon always restores
    unless replaced; below canon, the newest notes by their `at` restore first for as many places as the seat's
    count limit has free now, counting the seat's current live notes below canon."""
    decided: list[tuple[TimeRetired, str]] = []
    for seat in sorted({item.note["seat"] for item in found}):
        mine = [item for item in found if item.note["seat"] == seat]
        kept = [item for item in mine if (seat, item.note["number"]) in replaced]
        rest = [item for item in mine if item not in kept]
        canon = [item for item in rest if item.note["maturity"] == CANON]
        others = sorted((item for item in rest if item.note["maturity"] != CANON), key=lambda item: -item.note["at"])
        room = memory.room(seat)
        decided += [(item, "replaced") for item in kept]
        decided += [(item, "restore") for item in canon]
        decided += [(item, "restore") for item in others[:room]]
        decided += [(item, "left") for item in others[room:]]
    return decided


def written(change: Callable[[], object], seat: str, number: int) -> bool:
    """Make the change and answer whether it was written; a note that changed since it was read is named with the
    refusal on standard error and counts as not written, and the run goes on."""
    try:
        change()
    except SeatError as error:
        print(f"{seat}\t{number}\t{error}", file=sys.stderr)
        return False
    return True


def _replaced_arg(raw: str) -> tuple[str, int, str]:
    """One --replaced argument as its seat, note number and reason, refused when it is not SEAT:NUMBER=WHY."""
    target, sep, why = raw.partition("=")
    seat, colon, number = target.rpartition(":")
    if not sep or not colon or not seat or not number.isdigit() or not why.strip():
        raise ValueError(REPLACED_USAGE.format(raw=raw))
    return seat, int(number), why


def main(argv: Sequence[str] | None = None) -> int:
    """Lists the notes one swarm retired for a time to live that no longer exists and restores them with --apply,
    printing the counts."""
    parser = argparse.ArgumentParser(prog="python -m scripts.swarm.time_retired_restore")
    parser.add_argument("slug")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--replaced", action="append", default=[], help="SEAT:NUMBER=WHY; stays retired with this reason"
    )
    parser.add_argument("--batch", type=int, default=DEFAULT_BATCH)
    parser.add_argument("--pause", type=float, default=DEFAULT_PAUSE)
    args = parser.parse_args(argv)
    try:
        parsed = [_replaced_arg(raw) for raw in args.replaced]
    except ValueError as error:
        parser.error(str(error))
    replaced = {(seat, number): why for seat, number, why in parsed}
    connected = store.connect()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    try:
        by = str(clearance.holder(connected, args.slug, Who.from_env()))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    except SwarmError:
        parser.error(ONLY)
    memory: SeatMemory = connected.memory  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    found = time_retired(memory, args.slug)
    known = {(item.note["seat"], item.note["number"]) for item in found}
    if unknown := sorted(key for key in replaced if key not in known):
        parser.error(UNKNOWN_REPLACED.format(targets=", ".join(f"{seat}:{number}" for seat, number in unknown)))
    decided = decide(memory, found, replaced)
    for item, verdict in decided:
        print(f"{item.note['seat']}\t{item.note['number']}\t{item.note['maturity']}\t{verdict}")
    at = int(time() * 1000)
    applied = decided if args.apply else []
    counts: Counter[tuple[str, str]] = Counter()
    for index, (item, verdict) in enumerate(applied, 1):
        seat, number = item.note["seat"], item.note["number"]
        if verdict == "restore":
            change = partial(memory.restore, seat, number, by, REASON, at, item.retired)
        elif verdict == "replaced":
            record = {"by": by, "reason": replaced[(seat, number)], "at": at}
            change = partial(memory.rerecord, seat, number, item.retired, record)
        else:
            record = {"by": "cap", "reason": CAP_REASON, "at": at}
            change = partial(memory.rerecord, seat, number, item.retired, record)
        if written(change, seat, number):
            kind = "canon" if item.note["maturity"] == CANON else "other"
            counts[(kind, verdict)] += 1
        if index % args.batch == 0:
            sleep(args.pause)
    summary = {
        "canon_restored": counts[("canon", "restore")],
        "canon_replaced": counts[("canon", "replaced")],
        "restored": counts[("other", "restore")],
        "left": counts[("other", "left")],
    }
    if summary["canon_restored"] or summary["restored"]:
        try:
            note_index_job.start(args.slug, os.environ)
        except OSError as error:
            print(f"note index fill will retry on the next tick: {error}", file=sys.stderr)
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
