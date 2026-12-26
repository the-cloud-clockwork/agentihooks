"""The statistics parts a mutation run went without, and the files one of their tests is selected for."""

import json
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path


def jobs(parts: Iterable[int]) -> str:
    return ", ".join(f"gate-mutation-stats ({part})" for part in parts)


def reason(parts: Iterable[int]) -> str:
    return f"no statistics from {jobs(parts)}"


def levels(entry: str) -> set[str]:
    """Return an entry with everything that holds it: its file, its class and its function without parameters."""
    names = entry.partition("[")[0].split("::")
    return {entry, *("::".join(names[:count]) for count in range(1, len(names) + 1))}


def reaching(lost: Mapping[int, Collection[str]], entries: Iterable[str]) -> list[int]:
    """Return the lost parts that held a test of these entries: one that is an entry, lies in one or holds one."""
    chosen = set(entries)
    holders = {level for entry in chosen for level in levels(entry)}
    return [
        part
        for part, tests in sorted(lost.items())
        if any(test in holders or not chosen.isdisjoint(levels(test)) for test in tests)
    ]


def planned(folder: Path) -> list[int]:
    """Return the parts the measured plan in this statistics folder went without."""
    path = folder / "plan.json"
    return json.loads(path.read_text()).get("lost_parts", []) if path.is_file() else []
