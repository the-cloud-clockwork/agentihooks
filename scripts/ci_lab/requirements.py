from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

GIB = 1024**3
OVERHEAD = GIB // 2
MEMORY = {"static": 3 * GIB, "test": GIB, "stats": 3 * GIB, "mutant": 4 * GIB}
JOB_MEMORY = {("static", "lint"): GIB, ("static", "semgrep"): 3 * GIB // 2}
SOLO = frozenset({("static", "type-gate")})
RUN_LIMIT = 6 * GIB
LEAST = min(*MEMORY.values(), *JOB_MEMORY.values())
UNBOUNDED = 2**63 - 1


def job_of(members: Sequence[str]) -> str:
    """Return the job a unit's first member names before its first slash, empty for a unit with no member."""
    return members[0].partition("/")[0] if members else ""


def solo(kind: str, members: Sequence[str]) -> bool:
    """Whether a worker runs one unit of the kind and members at a time."""
    return (kind, job_of(members)) in SOLO


def memory_for(kind: str, members: Sequence[str] = ()) -> int:
    """Return the charge of a unit: its job's when that job was measured, else its kind's, else the largest."""
    return JOB_MEMORY.get((kind, job_of(members)), MEMORY.get(kind, max(MEMORY.values())))


def slots_for(free_slots: int, free_memory_bytes: int) -> int:
    """Return the free slots the free memory can fill with units of the least charge."""
    return min(free_slots, max(0, free_memory_bytes) // LEAST)


def _read(path: Path) -> int:
    try:
        value = int(path.read_text().strip())
    except (OSError, ValueError):
        return 0
    return value if 0 < value < 2**60 else 0


def budget(root: Path = Path("/sys/fs/cgroup")) -> int:
    for limit, usage in (
        ("memory.max", "memory.current"),
        ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes"),
    ):
        ceiling = _read(root / limit)
        current = _read(root / usage)
        if ceiling and current:
            return max(0, ceiling - max(OVERHEAD, current))
    return 0
