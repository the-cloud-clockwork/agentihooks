"""The lab worker's writable uv cache: a private copy of the node's read only uv cache for offline venv builds."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

__all__ = ["cache_for", "lent"]


def cache_for(source: Path, root: Path) -> Path:
    """Return the writable uv cache under root that venv builds read offline."""
    raise NotImplementedError


@contextmanager
def lent(source: Path, root: Path) -> Iterator[Path]:
    """Yield the copy cache_for returns, kept from removal until the block ends."""
    raise NotImplementedError
    yield
