"""One time restore of the learned notes the instruction register retired as superseded although they are unrelated
to the note that retired them. It embeds each such note and its successor and, where their cosine is under the
register's similarity floor, clears the retired record and stores the note's vector again, for as many notes as
the seat's learned cap has room: canon always, then insight, then the newest. A note that finds no room stays
retired and its record says so. It prints one line per unrelated note (seat, number, successor, cosine, restore or
left) and a summary, and writes only with --apply. Run as python -m scripts.swarm.learned_restore SLUG."""

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from time import time
from typing import Any

from scripts.gates import Who
from scripts.inbox.seats import CANON, SeatError, SeatMemory
from scripts.instruction_register import gateway, vectors
from scripts.instruction_register.model import Instruction, Vector
from scripts.instruction_register.ports import EmbeddingRefusal
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm_sources import note_namespace
from scripts.swarm import clearance, store
from scripts.swarm.store import SwarmError

SUPERSEDED = re.compile(r"superseded by learned note (\d+)")
WORKERS = 8  # pragma: no mutate
REASON = "unrelated to learned note {successor}: cosine {cosine:.4f} is under the similarity floor {floor}"
LEFT = "wrongly superseded, not restored, seat at cap"
KEPT = "{error}; its vector stays stored: {kept}"
ONLY = "only the operator or the master of the swarm restores learned notes"
UNCONFIGURED = "instruction gateway is not configured"


@dataclass(frozen=True)
class Unrelated:
    """A retired note whose cosine to its successor is under the floor, with the vector to store when it returns."""

    note: dict[str, Any]
    successor: int
    cosine: float
    vector: Vector


def successor(record: dict[str, Any]) -> int | None:
    """The number of the note the register retired this one for: named in the reason of a supersession, kept in
    the record of a note this command left out at the cap."""
    reason = str(record.get("reason"))
    if reason == LEFT:
        kept = record.get("successor")
        return kept if isinstance(kept, int) else None
    named = SUPERSEDED.fullmatch(reason)
    return int(named.group(1)) if named else None


def superseded(memory: SeatMemory, slug: str) -> list[tuple[dict[str, Any], int, str]]:
    """Every retired note of the swarm that the register retired for a later note of its seat, with that note's
    number and text, the notes an earlier run left out at the cap among them. The register writes the successor's
    occupant and time into the record, so a retirement typed by hand with the same reason is left out."""
    seats: dict[str, list[dict[str, Any]]] = {}
    found: list[tuple[dict[str, Any], int, str]] = []
    for note in memory.scoped(slug, "", all_seats=True, retired=True):
        record = note["retired"]
        number = successor(record)
        if number is None:
            continue
        if note["seat"] not in seats:
            seats[note["seat"]] = memory.learned(note["seat"])
        notes = seats[note["seat"]]
        if not 0 < number <= len(notes):
            continue
        later = notes[number - 1]
        if record.get("by") == later.get("occupant") and record.get("at") == later.get("at"):
            found.append((note, number, later["text"]))
    return found


def embedded(texts: Sequence[str], embed: Callable[[str], Vector]) -> dict[str, Vector]:
    """The vector of every text the embedding accepts. A text it refuses is left out, and so is a text its request
    fails on; each distinct failure is named once on standard error with the number of texts it cost."""

    def one(text: str) -> Vector | str | None:
        try:
            return embed(text)
        except EmbeddingRefusal:
            return None
        except ValueError as error:
            return str(error)

    with ThreadPoolExecutor(WORKERS) as pool:
        answers = dict(zip(texts, pool.map(one, texts)))
    failures = Counter(answer for answer in answers.values() if isinstance(answer, str))
    for failure, count in failures.items():
        print(f"not embedded\t{count}\t{failure}", file=sys.stderr)
    return {text: answer for text, answer in answers.items() if isinstance(answer, tuple)}


def unrelated(
    memory: SeatMemory, slug: str, embed: Callable[[str], Vector], floor: float
) -> tuple[list[Unrelated], int, int]:
    """The superseded notes whose cosine to their successor is under the floor, how many superseded notes were
    read and how many could not be judged because the embedding refused a text or its request failed."""
    pairs = superseded(memory, slug)
    held = embedded(sorted({text for note, _, successor in pairs for text in (note["text"], successor)}), embed)
    found: list[Unrelated] = []
    unjudged = 0
    for note, number, successor in pairs:
        if note["text"] not in held or successor not in held:
            unjudged += 1
            continue
        cosine = vectors.cosine(held[note["text"]], held[successor])
        if cosine < floor:
            found.append(Unrelated(note, number, cosine, held[note["text"]]))
    return found, len(pairs), unjudged


def split(memory: SeatMemory, found: list[Unrelated]) -> tuple[list[Unrelated], list[Unrelated]]:
    """The notes to restore and the notes left retired: per seat every canon note, then insight, then the newest,
    for as many notes below canon as the seat's learned cap has room."""
    restoring: list[Unrelated] = []
    left: list[Unrelated] = []
    for seat in sorted({item.note["seat"] for item in found}):
        mine = [item for item in found if item.note["seat"] == seat]
        ranked = sorted(
            (item for item in mine if item.note["maturity"] != CANON),
            key=lambda item: (item.note["maturity"] != "insight", -item.note["number"]),
        )
        room = memory.room(seat)
        restoring += [item for item in mine if item.note["maturity"] == CANON] + ranked[:room]
        left += ranked[room:]
    return restoring, left


def leave(memory: SeatMemory, item: Unrelated) -> None:
    """Keep the note retired and record that it was wrongly superseded and found no room."""
    record = {**item.note["retired"], "reason": LEFT, "successor": item.successor}
    memory.rerecord(item.note["seat"], item.note["number"], item.note["retired"], record)


def restore(memory: SeatMemory, item: Unrelated, by: str, floor: float, at: int) -> None:
    """Store the note's vector and bring the note back to its seat; the vector goes again when the seat's write
    fails for any reason, so a note is restored whole or stays retired. When Redis refuses to take the vector back
    too, the refusal says so: the vector stays until the next run stores it again or the register drops it."""
    from scripts.storage.errors import StoreError

    seat, number = item.note["seat"], item.note["number"]
    reason = REASON.format(successor=item.successor, cosine=item.cosine, floor=floor)
    store, namespace = RedisVectorStore(memory.redis), note_namespace(seat)
    store.put(namespace, Instruction(str(number), item.note["text"]), item.vector)
    try:
        memory.restore(seat, number, by, reason, at, item.note["retired"])
    except Exception as error:
        try:
            store.delete(namespace, str(number))
        except StoreError as kept:
            raise StoreError(KEPT.format(error=error, kept=kept)) from error
        raise


def written(change: Callable[[], None], item: Unrelated) -> bool:
    """Make the change and answer whether it was written; a note that changed since it was read, or that Redis
    refused, is named with the refusal on standard error and counts as not written, and the run goes on."""
    from scripts.storage.errors import StoreError

    try:
        change()
    except (SeatError, StoreError) as error:
        print(f"{item.note['seat']}\t{item.note['number']}\t{error}", file=sys.stderr)
        return False
    return True


def main(argv: Sequence[str] | None = None) -> int:
    """Lists the unrelated superseded notes of one swarm, restores them with --apply and prints the counts."""
    parser = argparse.ArgumentParser(prog="python -m scripts.swarm.learned_restore")
    parser.add_argument("slug")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    connected = store.connect()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    try:
        by = str(clearance.holder(connected, args.slug, Who.from_env()))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    except SwarmError:
        parser.error(ONLY)
    config = gateway.settings()
    if not config.key:
        parser.error(UNCONFIGURED)
    memory: SeatMemory = connected.memory  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    floor = config.similarity_floor
    found, read, unjudged = unrelated(memory, args.slug, gateway.GatewayEmbedder().embed, floor)
    restoring, left = split(memory, found)
    for verdict, items in (("restore", restoring), ("left", left)):
        for item in items:
            print(f"{item.note['seat']}\t{item.note['number']}\t{item.successor}\t{item.cosine:.4f}\t{verdict}")
    at = int(time() * 1000)
    applied: tuple[list[Unrelated], list[Unrelated]] = (restoring, left) if args.apply else ([], [])
    restored = sum(written(partial(restore, memory, item, by, floor, at), item) for item in applied[0])
    left_out = sum(written(partial(leave, memory, item), item) for item in applied[1])
    restoring_by_seat = Counter(item.note["seat"] for item in restoring)
    left_by_seat = Counter(item.note["seat"] for item in left)
    summary = {
        "floor": floor,
        "superseded": read,
        "unrelated": len(found),
        "unjudged": unjudged,
        "restored": restored,
        "left": left_out,
        "refused": len(applied[0]) + len(applied[1]) - restored - left_out,
        "seats": {
            seat: {"to_restore": restoring_by_seat[seat], "to_leave": left_by_seat[seat]}
            for seat in sorted(restoring_by_seat | left_by_seat)
        },
    }
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
