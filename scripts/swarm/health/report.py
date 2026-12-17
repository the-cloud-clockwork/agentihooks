"""The health findings line of swarm status text: the visible findings counted per kind, after the false positive
counts."""

from collections import Counter
from typing import Any


def text(found: list[dict[str, Any]], false_positives: dict[str, dict[str, int]]) -> str:
    """The status line counting the visible findings per kind, led by one false positives line when any finding was
    judged."""
    head = ""
    if false_positives:
        counts = (f"{kind} {row['false_positive']} of {row['judged']} judged" for kind, row in false_positives.items())
        head = "false positives  " + "  ".join(counts) + "\n"
    kinds = Counter(f["kind"] for f in found)
    return head + ("findings  " + "  ".join(f"{kind} {kinds[kind]}" for kind in sorted(kinds)) + "\n" if kinds else "")
