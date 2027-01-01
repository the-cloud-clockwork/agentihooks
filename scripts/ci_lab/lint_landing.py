from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


def changed(root: Path, promoted: str, previous: str = "origin/dev") -> tuple[str, ...]:
    return ()


def verdict(grades: Sequence[Mapping[str, Any]], repo: str, head: str, base: str) -> str:
    return "pending"


def check(root: Path, slug: str) -> None:
    pass
