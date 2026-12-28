"""The waiting entries that leave the hash `agentihooks-ci:waiting` without a grade of their own, and what one keeps of
a GitHub rate limit."""

import json
import math
import time
from collections.abc import Mapping
from typing import Any

from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.manifests import FetchLimited, FetchRefused
from scripts.ci_lab.store import PREFIX
from scripts.ci_lab.units import Priority
from scripts.storage.errors import StoreError

__all__ = ["WAITING", "YIELDING_TIERS", "let_go", "limit_end", "limit_of", "unanswered", "unhold_notice"]

LIMIT_WAIT_MS = 30_000
WAITING = f"{PREFIX}waiting"
YIELDING_TIERS = frozenset({Priority.HOTFIX, Priority.PULL_REQUEST})


def limit_of(error: Exception, now_ms: int) -> dict[str, int]:
    """Return what the waiting entry of a head keeps of a rate limit that ended its start: the time from which GitHub is
    asked again, at least `LIMIT_WAIT_MS` away since not every head has a quiet window; nothing for any other error."""
    if not isinstance(error, FetchLimited):
        return {}
    return {"limited_ms": max(math.ceil(error.until * 1000), now_ms + LIMIT_WAIT_MS)}


def limit_end(limit: Mapping[str, int]) -> str:
    """Return the end of a held head's line that names when its rate limit is over, empty without one."""
    if not limit:
        return ""
    return time.strftime(", asked again at %H:%M:%S UTC", time.gmtime(limit["limited_ms"] / 1000))


def unanswered(fetches: int, error: Exception) -> FetchRefused:
    """Return the reason a head is refused for after that many unanswered fetches in a row."""
    return FetchRefused(f"{fetches} fetches in a row got no answer or a server error, the last: {error}")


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
