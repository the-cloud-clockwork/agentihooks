"""Which connectors a profile home names, read from its doctrine record.

Every hook asks this first, so this module loads nothing of the host.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

MAX_BYTES = 4_096


@dataclass(frozen=True)
class Setting:
    """What a profile says about one connector; ``every`` is None where the connector's own number holds."""

    every: int | None
    max_bytes: int
    max_chars: int | None = None
    explicit_bytes: bool = field(default=True, compare=False)


def selected(declared: Mapping[str, Mapping[str, int] | bool], environ: Mapping[str, str]) -> dict[str, dict[str, int]]:
    from hooks import config

    value = environ.get("AGENTIHOOKS_CONNECTORS", config.AGENTIHOOKS_CONNECTORS).strip()
    if value.lower() in ("off", "false", "0", "no"):
        return {}
    if value.lower() in ("on", "true", "1", "yes"):
        value = "project-rules"
    named: dict[str, dict[str, int]] = {name.strip(): {} for name in value.split(",") if name.strip()}
    return {name: dict(row) for name, row in {**named, **declared}.items() if isinstance(row, Mapping)}


def settings(home: Path | None) -> dict[str, Setting]:
    from hooks.connectors import metadata
    from hooks.context.doctrine_triggers import INDEX

    record: object = None
    plain: list[str] | None = None
    if home is not None:
        try:
            record = json.loads((home / INDEX).read_text())
        except (OSError, ValueError):
            try:
                plain = metadata.read(home)
            except (OSError, ValueError):
                return {}
    found: object = (
        plain
        if plain is not None
        else cast(dict[str, object], record).get("connectors")
        if isinstance(record, dict)
        else None
    )
    rows: dict[str, dict[str, int] | bool]
    if isinstance(found, list):
        rows = {name: dict[str, int]() for name in cast(list[object], found) if isinstance(name, str)}
    else:
        rows = cast(dict[str, dict[str, int] | bool], found) if isinstance(found, dict) else {}
    return {
        name: Setting(row.get("every"), row.get("max_bytes", MAX_BYTES), row.get("max_chars"), "max_bytes" in row)
        for name, row in selected(rows, os.environ).items()
        if plain is None or name in plain
    }
