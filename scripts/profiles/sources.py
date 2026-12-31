"""Where each rendered rule and doctrine file came from: one trace row per file, written beside the render.

SessionStart records these rows into the session's injection trace, so a
correction can name a rule or doctrine file by its repo, path and blob.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DOCTRINE_URI = "doctrine://"


def path(name: str, target: str, root: Path) -> Path:
    return root / name / f"{target}.sources.json"


def blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _repo(file: Path) -> Path | None:
    return next((parent for parent in file.parents if (parent / ".git").exists()), None)


def _place(file: Path) -> tuple[Path | None, str]:
    repo = _repo(file)
    return repo, file.relative_to(repo).as_posix() if repo else str(file)


def _name(repo: Path | None, rel: str) -> str:
    return f"{repo.name}/{rel}" if repo else rel


def source(file: Path) -> str:
    return _name(*_place(file.resolve()))


def row(layer: str, file: Path) -> dict[str, Any]:
    file = file.resolve()
    data = file.read_bytes()
    repo, rel = _place(file)
    text = next((line.strip() for line in data.decode(errors="replace").splitlines() if line.strip()), "")
    return {
        "layer": layer,
        "source": _name(repo, rel),
        "locator": {"repo": str(repo or ""), "path": rel, "blob": blob(data)},
        "text": text,
    }


def doctrine_files(
    bundle: Path | None, dirs: list[tuple[str, Path]], user: Path | None = None, shared: Path | None = None
) -> list[Path]:
    from hooks.context.profile_chain import doctrine
    from hooks.doctrine.loader import own_sections
    from scripts.profiles import manifestos

    files = [doctrine(root) for root in (bundle, shared, user) if root is not None]
    for _, directory in dirs:
        files += dict.fromkeys([directory / "CLAUDE.md", *(path for _, path in own_sections(directory).values())])
    files += manifestos.paths(bundle, dirs, user, shared)
    return [file for file in files if file.is_file() and file.read_text().strip()]


@dataclass(frozen=True)
class Named:
    """A doctrine id, the file that holds it and the first words a session is told of it."""

    id: str
    file: Path
    text: str


def id_row(named: Named) -> dict[str, Any]:
    found = row("doctrine", named.file)
    text = next((line.strip() for line in named.text.splitlines() if line.strip()), found["text"])
    return {
        **found,
        "source": f"{DOCTRINE_URI}{named.id}",
        "locator": {**found["locator"], "id": named.id},
        "text": text,
    }


def rows(
    bundle: Path | None,
    dirs: list[tuple[str, Path]],
    rules: dict[str, Path],
    user: Path | None = None,
    shared: Path | None = None,
    ids: Iterable[Named] = (),
) -> list[dict[str, Any]]:
    found = [row("doctrine", file) for file in doctrine_files(bundle, dirs, user, shared)]
    return found + [row("rule", file) for file in rules.values()] + [id_row(named) for named in ids]


def write(dst: Path, found: list[dict[str, Any]]) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(found) + "\n")
