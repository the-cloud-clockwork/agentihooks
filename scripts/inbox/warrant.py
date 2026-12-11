"""The warrant of a canon learned note: the operator's quoted words or the evidence that earned it."""

from typing import Any

CANON = "canon"
NEEDED = "a canon note needs a warrant: pass the operator's quoted words or the evidence that earned it as --warrant"
ONLY_CANON = "only a canon note carries a warrant"
HELP = "what warrants a canon note: the operator's quoted words or the evidence that earned it"


def clean(warrant: str) -> str:
    """The warrant with every run of whitespace collapsed to one space and none at either end."""
    return " ".join(warrant.split())


def refusal(maturity: str, warrant: str) -> str:
    """Why a note of this maturity is refused with this cleaned warrant, empty when it stands."""
    if maturity == CANON:
        return "" if warrant else NEEDED
    return ONLY_CANON if warrant else ""


def held(note: dict[str, Any]) -> str:
    """The warrant the note carries when it is canon, empty for any other note."""
    return note.get("warrant", "") if note.get("maturity") == CANON else ""


def shown(note: dict[str, Any]) -> str:
    """The note's text, with its warrant after it when the note is canon and carries one."""
    kept = held(note)
    return f"{note['text']} (warrant: {kept})" if kept else note["text"]
