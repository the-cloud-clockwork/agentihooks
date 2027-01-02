"""Live check that nothing but an enforcement ends by time: with the clock ten years ahead an old canon note, an old
seat note, a register rule with an old end and an old focus row all stand, a rule goes only by the reason in its
ended field, a stored row of the deleted freeze verb still leaves, and no pass can end a culture line. It reads no
store and writes nothing outside process memory and a folder made for it."""

import json
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

DAY_MS = 86_400_000
AHEAD_MS = 1_956_528_000_000
SLUG = "sw"
MASTER_SEAT, WORKER_SEAT = f"master@{SLUG}", f"eng-1@{SLUG}"
OLD_END = {"at": 0, "renewed_at": 0, "ends_at": 7 * DAY_MS}
NOTES = {
    MASTER_SEAT: [{"occupant": "master", "text": "his order", "maturity": "canon", **OLD_END}],
    WORKER_SEAT: [{"occupant": "engineer", "text": "a lesson", "maturity": "note", "at": 0, "ends_at": 7 * DAY_MS}],
}
SOURCE = {"path": "rules/how-we-work.md"}
RULES = [
    {
        "id": "old",
        "words": "- Workers stop at 70 percent.",
        "source": SOURCE,
        "at": "2016-01-01",
        "ends_at": "2016-06-01",
    },
    {"id": "renewed", "words": "- Review twice.", "source": SOURCE, "at": "2016-01-01", "renewed_at": "2016-01-02"},
    {"id": "retired", "words": "- Never merge on a Friday.", "source": SOURCE, "ended": "his later words replaced it"},
]
FOCUS_ROWS = [
    {"verb": "focus", "target": "plans/a", "by": "operator", "at": 0, "ends_at": 7 * DAY_MS, "locked": True},
    {"verb": "focus", "target": "plans/b", "by": "master", "at": 0},
]
STORED_FREEZE = {"verb": "freeze", "target": "plans/c", "by": "master", "at": 0}


class _Pipe:
    """The batch read the seat memory makes: each list read is answered when the batch runs."""

    def __init__(self, lists: dict[str, list[str]]) -> None:
        self.lists = lists
        self.read: list[str] = []

    def __enter__(self) -> "_Pipe":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def lrange(self, key: str, start: int, end: int) -> None:
        self.read.append(key)

    def execute(self) -> list[list[str]]:
        return [self.lists.get(key, []) for key in self.read]


class _Redis:
    """A redis standing in for the reads of the seat memory; it has no write, so a pass that retires fails loudly."""

    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.sets: dict[str, set[str]] = {}

    def lrange(self, key: str, start: int, end: int) -> list[str]:
        return self.lists.get(key, [])

    def smembers(self, key: str) -> set[str]:
        return self.sets.get(key, set())

    def pipeline(self, transaction: bool = True) -> _Pipe:
        return _Pipe(self.lists)


def notes() -> dict[str, Any]:
    """What the seat memory reads and retires of an old canon note and an old seat note ten years later."""
    from scripts.inbox import seats

    redis = _Redis()
    memory = seats.SeatMemory(redis)
    for seat, held in NOTES.items():
        redis.lists[memory.key(seat, "learned")] = [json.dumps(note) for note in held]
    redis.sets[memory.learned_index(SLUG)] = {*NOTES}
    try:
        retired_by_the_pass: Any = memory.expire(SLUG, AHEAD_MS)
    except AttributeError as refusal:
        retired_by_the_pass = f"the pass wrote: {refusal}"
    live = [note["text"] for seat in NOTES for note in memory.learned(seat) if "retired" not in note]
    shared = [note["text"] for note in memory.scoped(SLUG, WORKER_SEAT)]
    return {"live": sorted(live), "read_by_a_worker": sorted(shared), "retired_by_the_pass": retired_by_the_pass}


def culture() -> dict[str, Any]:
    """Whether any pass is left that ends a culture line."""
    from scripts.inbox import seats
    from scripts.tick.steps import instruction_expiry

    return {
        "culture_has_an_expiry": hasattr(seats.SwarmCulture, "expire"),
        "the_tick_step_ends_culture": hasattr(instruction_expiry, "_culture"),
    }


def rules() -> dict[str, Any]:
    """Which rules of a register with old ends and one retirement on purpose lose their words."""
    from scripts.instruction_register import operator_rules

    with TemporaryDirectory() as folder:
        (Path(folder) / operator_rules.REGISTER).write_text(json.dumps({"version": 1, "rules": RULES}))
        lapsed = operator_rules.lapsed(Path(folder))
    return {"retired": list(lapsed.ids), "kept": len(lapsed.kept)}


def focus() -> dict[str, Any]:
    """Which old rows leave the ledger ten years later."""
    from scripts.swarm_ledger import ledger_freezes

    return {
        "focus_rows_ended": [row["target"] for row in FOCUS_ROWS if ledger_freezes.ended(row, AHEAD_MS)],
        "stored_freeze_ended": ledger_freezes.ended(STORED_FREEZE, AHEAD_MS),
    }


def played() -> dict[str, Any]:
    return {"notes": notes(), "culture": culture(), "rules": rules(), "focus": focus()}


def holds() -> bool:
    """Whether every standing entry still stands with the clock ten years ahead."""
    found = played()
    return (
        found["notes"]
        == {"live": ["a lesson", "his order"], "read_by_a_worker": ["a lesson", "his order"], "retired_by_the_pass": {}}
        and found["culture"] == {"culture_has_an_expiry": False, "the_tick_step_ends_culture": False}
        and found["rules"] == {"retired": ["retired"], "kept": 2}
        and found["focus"] == {"focus_rows_ended": [], "stored_freeze_ended": True}
    )


def report() -> dict[str, Any]:
    return {
        "machine": socket.gethostname(),
        "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "clock_of_the_check": datetime.fromtimestamp(AHEAD_MS / 1000, timezone.utc).isoformat(timespec="seconds"),
        **played(),
        "holds": holds(),
    }


def main() -> int:
    found = report()
    print(json.dumps(found, indent=2))
    return 0 if found["holds"] else 1


if __name__ == "__main__":
    sys.exit(main())
