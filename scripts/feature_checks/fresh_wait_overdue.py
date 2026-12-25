"""Live check that a landed fix waiting too long for its fresh session check is raised, asked of the installed health
finding over one task held in memory."""

import json
from typing import Any
from unittest.mock import MagicMock

SLUG = "probe"
BEGAN = 1_000
LIVE = 2_000
LANDINGS = {
    "pr": "https://github.com/o/r/pull/1",
    "open": f"https://github.com/o/r/commit/{'a' * 40}",
}


def raised() -> bool:
    """Whether a merged pull request and a direct landing are each raised once past their limit and not before, with a
    running build that holds them and without one."""
    from scripts.swarm import fresh_proof
    from scripts.swarm.health import fresh_wait

    def count(state: str, now_ms: int, held: bool) -> int:
        task = {"id": SLUG, "state": state, "awaiting": fresh_proof.FRESH, "pr_url": LANDINGS[state]}
        build = {"pr_url": LANDINGS[state], "repo": "o/r", "revision": "b" * 40, "published_ms": LIVE}
        store = MagicMock()

        def hmget(key: str, names: list[str]) -> list[Any]:
            return [json.dumps(build) if held and key == fresh_proof.BUILDS else None for _ in names]

        store.redis.hmget.side_effect = hmget
        return len(fresh_wait.findings(store, SLUG, [task], {f"tasks/{SLUG}/awaiting": {"at": BEGAN}}, now_ms))

    limits = ((True, LIVE + fresh_wait.HELD_MS), (False, BEGAN + fresh_wait.UNHELD_MS))
    return all(
        count(state, limit, held) == 0 and count(state, limit + 1, held) == 1
        for state in LANDINGS
        for held, limit in limits
    )
