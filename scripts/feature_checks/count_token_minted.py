"""Live check that the test count job of the Tests workflow mints no GitHub token and that the collect job mints its own
and reads it, read from the workflow of this checkout."""

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
MINT = "actions/create-github-app-token@"


def _minted(steps: list[dict[str, Any]]) -> list[int]:
    return [place for place, step in enumerate(steps) if str(step.get("uses", "")).startswith(MINT)]


def held(root: Path = ROOT) -> bool:
    """Whether only the collect job at the root mints the token, once, and a later step of it reads that token."""
    jobs = yaml.safe_load((root / ".github/workflows/test.yml").read_text(encoding="utf-8"))["jobs"]
    steps = jobs["collect"]["steps"]
    minted = _minted(steps)
    if _minted(jobs["test-count"]["steps"]) or len(minted) != 1:
        return False
    token = f"steps.{steps[minted[0]].get('id')}.outputs.token"
    return any(token in str(step) for step in steps[minted[0] + 1 :])
