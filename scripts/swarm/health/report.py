"""The health findings line of swarm status text: the visible findings counted per kind."""

from collections import Counter
from typing import Any


def text(found: list[dict[str, Any]]) -> str:
    """The status line counting the visible findings per kind."""
    kinds = Counter(f["kind"] for f in found)
    return "findings  " + "  ".join(f"{kind} {kinds[kind]}" for kind in sorted(kinds)) + "\n" if kinds else ""
