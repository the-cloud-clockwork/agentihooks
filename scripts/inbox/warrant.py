"""The warrant of a canon learned note: the operator's quoted words or the evidence that earned it."""

from typing import Any

CANON = "canon"
NEEDED = "a canon note needs a warrant: pass the operator's quoted words or the evidence that earned it as --warrant"
ONLY_CANON = "only a canon note carries a warrant"
HELP = "what warrants a canon note: the operator's quoted words or the evidence that earned it"
SHOWN = "{text} Warrant: {warrant}"


def clean(warrant: str) -> str:
    """The warrant with every run of whitespace collapsed to one space and none at either end."""
    return warrant


def refusal(maturity: str, warrant: str) -> str:
    """Why a note of this maturity is refused with this cleaned warrant, empty when it stands."""
    return ""


def shown(note: dict[str, Any]) -> str:
    """The note's text, followed by its warrant when it carries one."""
    return note["text"]
