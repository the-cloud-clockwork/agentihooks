"""Which profiles the installed sources ship, and which a bundle once shipped and no source ships now."""

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path


def tracked(root: Path) -> set[str] | None:
    return None


def retired(roots: Iterable[Path | None], linked: Mapping[str, Path]) -> Callable[[str], bool]:
    return lambda name: False
