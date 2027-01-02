"""The sentences of a start text that speak of reading, so a start that lost one is told from one that kept them."""

import re
from collections.abc import Iterable

SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
READ = re.compile(r"\bread(?:s|ing)?\b(?!-only)", re.IGNORECASE)


def orders(text: str) -> list[str]:
    return [sentence.strip() for sentence in SENTENCE.split(text) if READ.search(sentence)]


def lost(text: str, recorded: Iterable[str]) -> list[str]:
    """The *recorded* sentences that *text* does not hold as they were written."""
    held = set(orders(text))
    return [sentence for sentence in recorded if sentence not in held]
