import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from scripts.hive import names, registry

FIELD = "codex_renewal_authority"
BUNDLE_FILE = "codex-renewal.json"


def _selection(path: Path, field: str) -> str:
    try:
        record = json.loads(path.read_text())
    except (OSError, ValueError):
        return ""
    value = cast(dict[str, Any], record).get(field) if isinstance(record, dict) else None
    return value if isinstance(value, str) and names.valid(value) else ""


def snapshot(bundle: Path | None) -> str:
    return _selection(bundle / BUNDLE_FILE, "authority") if bundle is not None else ""


def install_snapshot(state: dict[str, Any], bundle: Path | None) -> None:
    state[FIELD] = snapshot(bundle)


def configured() -> str:
    return _selection(registry.home() / "state.json", FIELD)


def permits(flag: Any, selected: str, machine: str) -> bool:
    return str(flag).strip().lower() == "true" and names.valid(selected) and selected == machine


def allowed(environ: Mapping[str, str], flag: str) -> bool:
    return permits(environ.get(flag), configured(), registry.seeded_id())
