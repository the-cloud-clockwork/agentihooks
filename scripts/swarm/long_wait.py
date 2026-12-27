"""A worker whose wait cannot end soon hands its task over and frees its place; a successor starts when the wait ends."""

from dataclasses import dataclass
from typing import Any

from scripts.gates import quiet as quiet
from scripts.swarm import waits

LOGGED = "long-waits-logged"


@dataclass(frozen=True)
class Pass:
    store: Any
    slug: str
    ledger: Any
    reads: waits.Reads
    now_ms: int


def run(work: Pass) -> list[str]:
    """Return what the pass did."""
    return []
