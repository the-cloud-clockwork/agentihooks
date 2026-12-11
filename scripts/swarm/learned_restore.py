"""One time restore of the learned notes the instruction register retired as superseded although they are unrelated
to the note that retired them. It embeds each such note and its successor and, where their cosine is under the
register's similarity floor, clears the retired record and stores the note's vector again. It prints one line per
unrelated note (seat, number, successor, cosine) and a summary, and writes only with --apply. Run as
python -m scripts.swarm.learned_restore SLUG."""

import argparse
import json
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from time import time
from typing import Any

from scripts.gates import Who
from scripts.inbox.seats import SeatError, SeatMemory
from scripts.instruction_register import gateway
from scripts.instruction_register.model import Instruction, Vector
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm_sources import NoteSource
from scripts.swarm import clearance, store
from scripts.swarm.store import SwarmError

REASON = "unrelated to learned note {successor}: cosine {cosine:.4f} is under the similarity floor {floor}"
ONLY = "only the operator or the master of the swarm restores learned notes"
UNCONFIGURED = "instruction gateway is not configured"


@dataclass(frozen=True)
class Unrelated:
    """A retired note whose cosine to its successor is under the floor, with the vector to store when it returns."""

    note: dict[str, Any]
    successor: int
    cosine: float
    vector: Vector


def unrelated(
    memory: SeatMemory, slug: str, embed: Callable[[str], Vector], floor: float
) -> tuple[list[Unrelated], int, int]:
    """The superseded notes whose cosine to their successor is under the floor, how many superseded notes were
    read and how many could not be judged because the embedding refused a text."""
    raise NotImplementedError


def restore(memory: SeatMemory, item: Unrelated, by: str, floor: float, at: int) -> bool:
    """Bring the note back to its seat and store its vector; False when the note changed since it was read."""
    seat, number = item.note["seat"], item.note["number"]
    reason = REASON.format(successor=item.successor, cosine=item.cosine, floor=floor)
    try:
        memory.restore(seat, number, by, reason, at, item.note["retired"])
    except SeatError:
        return False
    instruction = Instruction(str(number), item.note["text"])
    RedisVectorStore(memory.redis).put(NoteSource(memory, seat).namespace, instruction, item.vector)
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
    for item in found:
        print(f"{item.note['seat']}\t{item.note['number']}\t{item.successor}\t{item.cosine:.4f}")
    at = int(time() * 1000)
    restored = sum(restore(memory, item, by, floor, at) for item in found) if args.apply else 0
    summary = {
        "floor": floor,
        "superseded": read,
        "unrelated": len(found),
        "unjudged": unjudged,
        "restored": restored,
        "seats": dict(sorted(Counter(item.note["seat"] for item in found).items())),
    }
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
