"""The branch and pull request head refs of each repository, listed once for every head one release step starts.

No listing names the head it is asked for, so 20 slow passes of 26 December 2026 asked for the same refs 27 times, up to
seven times in one pass, at about 1.9 seconds each. The scheduler takes in the pushes of a pass before that step, so its
listing is never older than the push of a head the step looks at.
"""

from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

__all__ = ["once", "shared", "sharing"]

Refs = Mapping[str, str]

_kept: ContextVar[dict[str, Refs] | None] = ContextVar("kept", default=None)


@contextmanager
def shared() -> Generator[None]:
    """Keep the first answer of each repository for the calls inside on this thread, and drop them at the end."""
    token = _kept.set({})
    try:
        yield
    finally:
        _kept.reset(token)


def sharing() -> bool:
    """Whether the caller runs inside `shared`."""
    return _kept.get() is not None


def once(repo: str, read: Callable[[], Refs]) -> Refs:
    """Return the head of each ref by its name, read once inside `shared` and at every call outside. A read that raises
    is not kept."""
    kept = _kept.get()
    if kept is None:
        return read()
    if repo not in kept:
        kept[repo] = read()
    return kept[repo]
