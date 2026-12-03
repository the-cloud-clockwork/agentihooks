"""Remember whether a harness's last launch found the quota pool empty, so the next one tries bare first."""

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from scripts import session_bands

FILE = "launch-preference.json"
Mode = Literal["pool", "bare"]


def _home(environ: Mapping[str, str]) -> Path:
    return Path(environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")


def path(environ: Mapping[str, str]) -> Path:
    return _home(environ) / FILE


def _load(target: Path) -> dict[str, object]:
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def remember(harness: str, mode: Mode, environ: Mapping[str, str], now: float | None = None) -> None:
    target = path(environ)
    target.parent.mkdir(parents=True, exist_ok=True)
    stored = _load(target)
    stored[harness] = {"mode": mode, "at": time.time() if now is None else now}
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(json.dumps(stored), encoding="utf-8")
    os.replace(temporary, target)


def preferred(
    harness: str,
    environ: Mapping[str, str],
    now: float | None = None,
    fresh_seconds: float = session_bands.FRESH_SECONDS,
) -> Mode:
    entry = _load(path(environ)).get(harness)
    if not isinstance(entry, dict) or entry.get("mode") != "bare":
        return "pool"
    at = entry.get("at")
    if not isinstance(at, (int, float)):
        return "pool"
    timestamp = time.time() if now is None else now
    return "bare" if timestamp - at <= fresh_seconds else "pool"
