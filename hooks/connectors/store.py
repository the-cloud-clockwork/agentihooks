"""What each session's connectors keep between events: one file per session, never shared by two."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, cast

ABANDONED_S = 7 * 24 * 3600


@dataclass
class Kept:
    """Per connector: its state, the tool calls since its last refresh, and the tool calls it waits between two."""

    state: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    calls: dict[str, int] = field(default_factory=dict[str, int])
    every: dict[str, int] = field(default_factory=dict[str, int])


def folder() -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return Path(AGENTIHOOKS_HOME) / "connectors"


def _path(session: str) -> Path:
    return folder() / f"{hashlib.sha256(session.encode()).hexdigest()[:32]}.json"


def _read(path: Path) -> Kept:
    try:
        found: object = json.loads(path.read_text())
    except (OSError, ValueError):
        return Kept()
    rows = cast(dict[str, dict[str, Any]], found) if isinstance(found, dict) else {}
    return Kept(rows.get("state") or {}, rows.get("calls") or {}, rows.get("every") or {})


@contextmanager
def opened(session: str) -> Iterator[Kept]:
    """What the session keeps, locked against its other hooks and saved when the block ends well."""
    from hooks.context.broadcast import _file_lock  # pyright: ignore[reportPrivateUsage, reportUnknownVariableType]

    path = _path(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _file_lock(path):
        kept = _read(path)
        yield kept
        staged = path.with_suffix(".tmp")
        staged.write_text(json.dumps(asdict(kept)))
        staged.replace(path)


def _drop(path: Path) -> None:
    path.unlink(missing_ok=True)
    Path(f"{path}.lock").unlink(missing_ok=True)


def forget(session: str) -> None:
    """Remove what the session kept, and what sessions that never ended left a week ago."""
    _drop(_path(session))
    for path in folder().glob("*.json"):
        if time.time() - path.stat().st_mtime > ABANDONED_S:
            _drop(path)
