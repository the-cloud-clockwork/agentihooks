"""Live check that no skill text of the loaded bundle tells of the retired review rounds."""

import os
import re
from pathlib import Path
from typing import Any, cast

RETIRED = re.compile(r"after (?:two|three) rounds", re.IGNORECASE)
FOLDERS = (".claude/skills", ".codex/skills", "profiles/*/.claude/skills", "profiles/*/.codex/skills")
SUFFIXES = {".md", ".json", ".yml", ".yaml"}


def free_of_rounds() -> bool:
    """Whether the loaded bundle has skill texts and none of them holds the retired words."""
    from hooks.context import profile_chain

    chain = cast(Any, profile_chain)
    bundle = cast(Path | None, chain.bundle_path(chain.read_state(), os.environ))
    if bundle is None:
        return False
    files = [file for folder in FOLDERS for root in bundle.glob(folder) for file in root.rglob("*")]
    texts = [file.read_text(errors="ignore") for file in files if file.suffix in SUFFIXES and file.is_file()]
    return bool(texts) and not any(RETIRED.search(" ".join(text.split())) for text in texts)
