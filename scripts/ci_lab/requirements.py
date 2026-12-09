from __future__ import annotations

from pathlib import Path

GIB = 1024**3
OVERHEAD = GIB // 2
MEMORY = {"static": 3 * GIB, "test": GIB, "stats": 3 * GIB, "mutant": 3 * GIB}
UNBOUNDED = 2**63 - 1


def memory_for(kind: str) -> int:
    return MEMORY.get(kind, max(MEMORY.values()))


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
