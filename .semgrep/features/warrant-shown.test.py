from pathlib import Path
from typing import Any

from scripts.inbox import note_age, warrant
from scripts.swarm import learned_cli

NOTE = {"maturity": "canon", "text": "x", "seat": "eng-1@sw", "number": 1, "warrant": "w"}

# ruleid: feature-warrant-shown
line = f"- {note_age.label(NOTE, 0)}: {NOTE['text']}"

# ok: feature-warrant-shown
line = f"- {note_age.label(NOTE, 0)}: {warrant.shown(NOTE)}"

# ruleid: feature-warrant-shown
row = f"{NOTE['seat']}\t{NOTE['number']}\t{NOTE['maturity']}\t{NOTE['text']}"

# ok: feature-warrant-shown
row = learned_cli.row(NOTE, 0)


def _list_learned(store: Any, slug: str, seat: str, *, all_seats: bool) -> None:
    for note in store.memory.scoped(slug, seat, all_seats=all_seats):
        # ruleid: feature-warrant-shown
        print(note["text"])


def _list_learned(store: Any, slug: str, seat: str, *, all_seats: bool) -> None:
    # ok: feature-warrant-shown
    learned_cli.listing(store.memory.scoped(slug, seat, all_seats=all_seats), 0)


def _age_readers(source: str) -> dict[str, bool]:
    return {}


def _readers_under(root: Path) -> dict[str, bool]:
    found: dict[str, bool] = {}
    for path in sorted(root.rglob("*.py")):
        # ruleid: feature-warrant-shown
        found |= _age_readers(path.read_text())
    return found


def _readers_under(root: Path) -> dict[str, bool]:
    found: dict[str, bool] = {}
    for path in sorted(root.rglob("*.py")):
        source = path.read_text()
        if "note_age" in source:
            # ok: feature-warrant-shown
            found |= _age_readers(source)
    return found
