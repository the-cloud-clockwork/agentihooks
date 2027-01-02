"""The skills a Claude home lists by name only, under ``skillOverrides`` of its settings. Each keeps its SKILL.md, so its
typed command answers; its description leaves the start.

In a harness's own home the names agentihooks wrote stand in the install state: only those are ever taken out, and a
value the operator set for a skill stays.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from pathlib import Path
from typing import Any, cast

from scripts.profiles import skills_cache

SETTING = "skillOverrides"
NAME_ONLY = "name-only"
KEY = skills_cache.NAMED


def others(held: Mapping[str, str], written: Collection[str]) -> dict[str, str]:
    """The overrides of a home without the names agentihooks wrote there."""
    return {name: value for name, value in held.items() if name not in written or value != NAME_ONLY}


def merged(held: Mapping[str, str], names: Iterable[str]) -> dict[str, str]:
    """The overrides with *names* by name only; a skill that has a value keeps it."""
    return {**dict.fromkeys(sorted(names), NAME_ONLY), **held}


def named(home: Path) -> set[str]:
    """The skills this home lists by name only."""
    from scripts.targets._common import install_module

    path = home / "settings.json"
    settings: Mapping[str, Any] = install_module().load_json(path) if path.is_file() else {}
    held = cast(dict[str, str], settings.get(SETTING) or {})
    return {name for name, value in held.items() if value == NAME_ONLY}


def install(home: Path, names: Collection[str]) -> None:
    """Bring the overrides of a harness's own home in line with *names* and record which of them stand there."""
    from scripts.targets._common import install_module

    _i: Any = install_module()
    path = home / "settings.json"
    held: dict[str, Any] = _i.load_json(path) if path.is_file() else {}
    state: dict[str, Any] = _i._load_state()
    written = cast(list[str], state.get(KEY) or [])
    before = cast(dict[str, str], held.get(SETTING) or {})
    his = others(before, written)
    found = merged(his, names)
    if found != before:
        rest = {key: value for key, value in held.items() if key != SETTING}
        _i.save_json(path, {**rest, **({SETTING: found} if found else {})})
    if (ours := sorted(set(names) - his.keys())) != written:
        state[KEY] = ours
        _i._save_state(state)
