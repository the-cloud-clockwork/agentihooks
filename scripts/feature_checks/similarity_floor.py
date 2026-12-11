"""Live check of the instruction register's similarity floor: a registration whose reranker and judge mark every
candidate retires only the stored instruction whose own cosine meets the floor, search still returns candidates
under it, the judge is told to replace only the same specific subject, and the restore command judges a superseded
note unrelated by its cosine to its successor. It prints one line per part, reads no files and writes nothing
outside process memory."""

import sys
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

from scripts.instruction_register import gateway, vectors
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import MemoryEmbedder, MemorySource, MemoryVectorStore
from scripts.instruction_register.model import Candidate, Instruction, Vector
from scripts.swarm import learned_restore

HELD = "the {part} holds the similarity floor"
LACKS = "FAIL: the {part} lacks {what}"
NEW = "new"
FLOOR = vectors.SIMILARITY_FLOOR
SAME: Vector = (1.0, 0.0)
CLOSE: Vector = (4.0, 3.0)
DISTANT: Vector = (3.0, 4.0)
UNRELATED = tuple(f"unrelated-{number}" for number in range(10))
WRITER = "engineer"
RECORD = {"by": WRITER, "reason": "superseded by learned note 3", "at": 3, "successor": 3}
NOTES: list[dict[str, Any]] = [
    {"occupant": WRITER, "text": "distant", "at": 1, "maturity": "note", "retired": RECORD},
    {"occupant": WRITER, "text": "close", "at": 2, "maturity": "note", "retired": RECORD},
    {"occupant": WRITER, "text": "same", "at": 3, "maturity": "note"},
]
EMBEDDED = {"distant": DISTANT, "close": CLOSE, "same": SAME}


def _rerank(text: str, candidates: Sequence[Candidate], k: int) -> tuple[Candidate, ...]:
    """A reranker's answer that scores every candidate as fully relevant."""
    return tuple(Candidate(candidate.instruction, 1.0) for candidate in candidates[:k])


def _judge(text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
    """A judge's answer that marks every candidate."""
    return tuple(candidate.instruction.ref for candidate in candidates)


def _scoped(slug: str, address: str, *, all_seats: bool, retired: bool) -> list[dict[str, Any]]:
    """The seat memory's read of the swarm's notes: the retired ones, or the live ones."""
    listed = [{**note, "seat": "eng-1@sw", "number": number} for number, note in enumerate(NOTES, 1)]
    return [note for note in listed if ("retired" in note) == retired]


def _learned(address: str) -> list[dict[str, Any]]:
    """The seat memory's read of one seat's notes."""
    return NOTES


def _line(part: str, missing: list[str]) -> str:
    return LACKS.format(part=part, what=", ".join(missing)) if missing else HELD.format(part=part)


def _engine() -> tuple[Register, MemorySource]:
    entries = [Instruction("related", "related"), *(Instruction(ref, ref) for ref in UNRELATED)]
    store = MemoryVectorStore()
    for entry in entries:
        store.put("seat", entry, SAME if entry.ref == "related" else DISTANT)
    source = MemorySource({"seat": entries})
    eager: Any = SimpleNamespace(rerank=_rerank, judge=_judge)
    return Register(MemoryEmbedder({NEW: SAME}), eager, eager, store, source, similarity_floor=FLOOR), source


def _selection() -> str:
    """Register.register: a judge that marks every candidate retires the related instruction and no unrelated one."""
    engine, source = _engine()
    outcome = engine.register("seat", NEW, NEW)
    checks = (
        ("the related instruction retired", outcome.removed == ("related",)),
        ("every unrelated instruction kept", tuple(entry.ref for entry in source.entries("seat")) == UNRELATED),
    )
    return _line("selection", [what for what, held in checks if not held])


def _search() -> str:
    """Register.search: candidates under the floor are still returned."""
    engine, _ = _engine()
    found = {candidate.instruction.ref for candidate in engine.search("seat", NEW)}
    checks = (("candidates under the floor returned", len(found & set(UNRELATED)) == 9),)
    return _line("search", [what for what, held in checks if not held])


def _judge_wording() -> str:
    """The judge request: replace only the same specific subject, keep a different one however new."""
    prompt = gateway.JUDGE_PROMPT
    checks = (
        ("the same specific subject clause", "give guidance about the same specific subject" in prompt),
        ("the different subject clause", 'A candidate about a different subject is always "keep"' in prompt),
        ("the newest wins clause removed", "the newest instruction wins" not in prompt),
    )
    return _line("judge wording", [what for what, held in checks if not held])


def _restore_judgment() -> str:
    """learned_restore.unrelated: of two superseded notes only the one under the floor is found."""
    memory: Any = SimpleNamespace(scoped=_scoped, learned=_learned)
    found, read, unjudged = learned_restore.unrelated(memory, "sw", EMBEDDED.__getitem__, FLOOR)
    checks = (
        ("both superseded notes read", read == 2 and unjudged == 0),
        ("only the note under the floor found", [item.note["number"] for item in found] == [1]),
    )
    return _line("restore judgment", [what for what, held in checks if not held])


def lines() -> list[str]:
    """One line per part of the feature, failing where the part lacks what it must hold."""
    return [_selection(), _search(), _judge_wording(), _restore_judgment()]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
