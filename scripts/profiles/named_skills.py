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


def settle(settings: dict[str, Any], written: Collection[str], names: Iterable[str]) -> list[str]:
    """Put *names* into the settings in place of the ones *written* before; the names that now stand there are ours."""
    held = cast(dict[str, str], settings.get(SETTING) or {})
    his = {name: value for name, value in held.items() if name not in written or value != NAME_ONLY}
    ours = sorted(set(names) - set(his))
    if found := {**his, **dict.fromkeys(ours, NAME_ONLY)}:
        settings[SETTING] = found
    else:
        settings.pop(SETTING, None)
    return ours


def named(home: Path) -> set[str]:
    """The skills this home lists by name only."""
    from scripts.targets._common import install_module

    path = home / "settings.json"
    settings: Mapping[str, Any] = install_module().load_json(path) if path.is_file() else {}
    return {name for name, value in (settings.get(SETTING) or {}).items() if value == NAME_ONLY}


def install(home: Path, names: Iterable[str]) -> None:
    """Settle the settings of a harness's own home and record what was written there."""
    from scripts.targets._common import install_module

    _i: Any = install_module()
    path = home / "settings.json"
    settings: dict[str, Any] = _i.load_json(path) if path.is_file() else {}
    state: dict[str, Any] = _i._load_state()
    before = dict(settings)
    written = cast(list[str], state.get(KEY) or [])
    ours = settle(settings, written, names)
    if settings != before:
        _i.save_json(path, settings)
    if ours != written:
        state[KEY] = ours
        _i._save_state(state)
