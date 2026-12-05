"""Transfer rows written straight into a swarm's transfers hash, with their binding state and age set by the test."""

import json
from typing import Any

from scripts.swarm.store import RedisStore

DOC = "# Handoff v2\n## Next\nCheck the saved proof and verify it passed.\n## Read first\nNone\n"
DAY = 24 * 60 * 60 * 1000
NOW = 30 * DAY


def put_row(store: RedisStore, name: str, state: str, at: int, **row: Any) -> str:
    """A row of task t9 handed from one gone session to another, its binding ``state`` since ``at``."""
    binding = {"state": state} if state == "pending" else {"state": state, "at": at, "session": "sw-gone-b"}
    stored = {
        "id": name,
        "reason": "recycle",
        "seat": "eng-9@sw",
        "task": "t9",
        "predecessor": "sw-gone-a",
        "successor": "sw-gone-b",
        "at": at,
        "handoff": DOC,
        "next": "",
        "continuity": {"state": "confirmed"},
        "binding": binding,
        **row,
    }
    store.redis.hset(store.key("sw", "transfers"), name, json.dumps(stored))
    return name
