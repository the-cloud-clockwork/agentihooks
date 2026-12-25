"""Which connectors a profile home names, read from its doctrine record.

Every hook asks this first, so this module loads nothing of the host.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast

MAX_BYTES = 4_096


@dataclass(frozen=True)
class Setting:
    """What a profile says about one connector; ``every`` is None where the connector's own number holds."""

    every: int | None
    max_bytes: int


def settings(home: Path | None) -> dict[str, Setting]:
    """The connectors the home names, none without a home or a readable record."""
    from hooks.context.doctrine_triggers import INDEX

    if home is None:
        return {}
    try:
        record: object = json.loads((home / INDEX).read_text())
    except (OSError, ValueError):
        return {}
    found: object = cast(dict[str, object], record).get("connectors") if isinstance(record, dict) else None
    rows = cast(dict[str, dict[str, int]], found) if isinstance(found, dict) else {}
    return {name: Setting(row.get("every"), row.get("max_bytes", MAX_BYTES)) for name, row in rows.items()}
