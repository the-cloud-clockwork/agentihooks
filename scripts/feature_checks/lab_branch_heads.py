"""Live check that the installed CI lab looks for the head of an old grade among the branches before it reads the open
pull requests, asked of its listing over readings in memory."""

from typing import Any, cast
from unittest.mock import patch

REPO = "https://github.com/example/repo"


def asked_before_pulls() -> bool:
    """Whether a head a branch holds is found with no reading of the pull requests, and one no branch holds is looked
    for in them and then in the branches once more, where a branch made meanwhile holds it."""
    from scripts.ci_lab import stale_heads

    held, late, order = "a" * 40, "b" * 40, list[str]()

    def branches(repo: str) -> frozenset[str]:
        order.append("branches")
        return frozenset({held, late} if "pulls" in order else {held})

    def pulls(slug: str, auth: Any) -> frozenset[str]:
        order.append("pulls")
        return frozenset()

    wanted = stale_heads.OpenHeads(cast(Any, str), branches)
    with patch.object(stale_heads, "_settled", pulls):
        found = held in wanted(REPO, frozenset({held})) and order == ["branches"]
        order.clear()
        kept = late in wanted(REPO, frozenset({held, late}))
    return found and kept and order == ["branches", "pulls", "branches"]
