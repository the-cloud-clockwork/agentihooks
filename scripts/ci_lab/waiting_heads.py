"""The waiting entries that leave the hash `agentihooks-ci:waiting` without a grade of their own."""

import json
from typing import Any

from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.store import PREFIX
from scripts.ci_lab.units import Priority
from scripts.storage.errors import StoreError

__all__ = ["WAITING", "YIELDING_TIERS", "let_go", "unhold_notice"]

WAITING = f"{PREFIX}waiting"
YIELDING_TIERS = frozenset({Priority.HOTFIX, Priority.PULL_REQUEST})


def let_go(client: Any, name: str, error: Exception) -> None:
    """Drop a waiting head whose start ended in an unnamed error, unless the store failed: that head starts again."""
    if not isinstance(error, StoreError):
        client.hdel(WAITING, name)


def unhold_notice(client: Any, request: GradeRequest) -> None:
    """Drop the waiting notice a request's head left in either class once a pull request names it: the fields it was
    held under, `<repo>|<head>|<tier>`, only when that entry's own request holds the same head and names no pull
    request."""
    if not request.pull_number:
        return
    for tier in YIELDING_TIERS:
        name = f"{request.repo}|{request.head}|{int(tier)}"
        held = client.hget(WAITING, name)
        if held is None:
            continue
        waiting = json.loads(held)["request"]
        if waiting["head"] == request.head and not waiting.get("pull_number"):
            client.hdel(WAITING, name)
