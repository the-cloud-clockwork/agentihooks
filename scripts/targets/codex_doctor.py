"""What the Codex doctor proves on a compiled home: the start file, the limit and the skill copies."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scripts.profiles import doctrine, skills_cache

START_LIMIT = 32_768


def compiled_home(home: Path, settings: Mapping[str, Any], skills: Path) -> list[tuple[bool, str]]:
    """The checks of a compiled home, none for an inline one: that keeps its raised limit."""
    if not (home / doctrine.DIR).is_dir():
        return []
    start = home / "AGENTS.md"
    size = start.stat().st_size if start.is_file() else 0
    limit = settings.get("project_doc_max_bytes")
    links = [path for path in skills.iterdir() if path.is_symlink()] if skills.is_dir() else []
    faulty = sorted({path.name for path in (*links, *skills_cache.verify(skills))})
    recorded = sum(path.parent == skills for path in skills_cache.rows())
    held = ", ".join(faulty) or f"{recorded} recorded"
    return [
        (0 < size < START_LIMIT, f"AGENTS.md is under {START_LIMIT} bytes: {size}"),
        (limit is None, f"no project_doc_max_bytes in config.toml: {'unset' if limit is None else limit}"),
        (not faulty, f"every skill copy matches its record and none is a link: {held}"),
    ]
