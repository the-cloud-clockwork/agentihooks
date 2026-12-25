"""What a grade does with a check run post that was refused: a completed check run GitHub answered as invalid is kept on
the grade with its conclusion and is posted no more, and every other refusal holds posts until a later pass."""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import TYPE_CHECKING

from scripts.ci_lab.checks import PostInvalid, PostRefused

if TYPE_CHECKING:
    from scripts.ci_lab.scheduler import State

__all__ = ["conclusion", "take"]


def take(
    state: State, move: tuple[str, str, str | None], error: Exception, held: MutableMapping[str, int], until: int
) -> list[str]:
    """Record one refused move and return its actions. A completed check run GitHub answered as invalid settles on the
    grade and holds nothing; any other refusal GitHub answers holds the grade's posts until `until`, and one of the
    App token or the network holds the posts of the repository in `held`."""
    check, status, verdict = move
    if isinstance(error, PostInvalid) and status == "completed":
        state.refused_checks[check] = {"conclusion": str(verdict), "reason": str(error)}
        return [f"refused {check} {status} on {state.head} for good: {error}"]
    if isinstance(error, PostRefused):
        state.hold = until
    else:
        held[state.repo] = until
    if not isinstance(error, PostInvalid):
        return [f"held {check} {status} on {state.head} for a later pass: {error}"]
    return [] if error.repeated else [f"refused {check} {status} on {state.head} until its body changes: {error}"]


def conclusion(state: State, check: str) -> str:
    """Return the conclusion a completed check run settled on: the one kept when it was refused, else the posted one."""
    refused = state.refused_checks.get(check)
    return refused["conclusion"] if refused else str(state.posted[check][1])
