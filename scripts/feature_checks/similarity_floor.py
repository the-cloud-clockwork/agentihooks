"""Live check of the instruction register's similarity floor: a registration whose reranker and judge mark every
candidate retires only the stored instruction whose own cosine meets the floor, search still returns candidates
under it, and the judge is told to replace only the same specific subject. It prints one line per part, reads no
files and writes nothing outside process memory."""

import sys

from scripts.instruction_register import gateway
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import EagerModels, MemoryEmbedder, MemorySource, stored
from scripts.instruction_register.model import Floors, Vector

HELD = "the {part} holds the similarity floor"
LACKS = "FAIL: the {part} lacks {what}"
NEW = "new"
SAME: Vector = (1.0, 0.0)
DISTANT: Vector = (3.0, 4.0)
UNRELATED = tuple(f"unrelated-{number}" for number in range(10))


def _line(part: str, missing: list[str]) -> str:
    return LACKS.format(part=part, what=", ".join(missing)) if missing else HELD.format(part=part)


def _engine() -> tuple[Register, MemorySource]:
    source, store = stored("seat", {"related": SAME, **dict.fromkeys(UNRELATED, DISTANT)})
    models = EagerModels()
    return Register(MemoryEmbedder({NEW: SAME}), models, models, store, source, floors=Floors()), source


def _selection() -> str:
    """Register.register: a judge that marks every candidate retires the related instruction and no unrelated one,
    and the new instruction is indexed under its ref."""
    engine, source = _engine()
    outcome = engine.register("seat", NEW, NEW)
    checks = (
        ("the related instruction retired", outcome.removed == ("related",)),
        ("every unrelated instruction kept", tuple(entry.ref for entry in source.entries("seat")) == UNRELATED),
        ("the new instruction indexed", NEW in engine.store.references("seat")),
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


def lines() -> list[str]:
    """One line per part of the feature, failing where the part lacks what it must hold."""
    return [_selection(), _search(), _judge_wording()]


def main() -> int:
    found = lines()
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
