from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import cast

FILE = ".agentihooks-connectors.json"


def read(home: Path) -> list[str] | None:
    try:
        value: object = json.loads((home / FILE).read_text())
    except FileNotFoundError:
        return None
    names: object = cast(dict[str, object], value).get("connectors") if isinstance(value, dict) else None
    if not isinstance(names, list) or any(not isinstance(name, str) or not name for name in cast(list[object], names)):
        raise ValueError("connector metadata requires a list of names")
    return cast(list[str], names)


def write(home: Path, names: Sequence[str]) -> None:
    from scripts.aicode_tokens import atomic_write

    home.mkdir(parents=True, exist_ok=True)
    atomic_write(home / FILE, (json.dumps({"connectors": sorted(set(names))}) + "\n").encode(), 0o600)
