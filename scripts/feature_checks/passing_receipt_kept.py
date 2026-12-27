"""Live check that a passing receipt and the build note its proof removed hold against a session that read the fix as
pending before and answers later with no pass, asked of the installed session start over a store held in memory."""

import json
from typing import Any
from unittest.mock import patch

SLUG = "probe"
CHECK = "probe-passing-receipt"
LANDING = "https://github.com/o/r/pull/1"
LIVE_MS = 1


class _Store:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}

    def hget(self, name: str, field: str) -> str | None:
        return self.hashes.get(name, {}).get(field)

    def hmget(self, name: str, fields: list[str]) -> list[str | None]:
        return [self.hget(name, field) for field in fields]

    def hset(self, name: str, field: str, value: str) -> None:
        self.hashes.setdefault(name, {})[field] = value

    def hdel(self, name: str, field: str) -> None:
        self.hashes.get(name, {}).pop(field, None)

    def hscan(self, name: str, cursor: int, count: int) -> tuple[int, dict[str, str]]:
        return 0, dict(self.hashes.get(name, {}))

    def run_step(self, body: Any, script: Any) -> Any:
        return body(self)


def kept() -> bool:
    """Whether the first session's pass outlives the second one's late no with no build note left, and a no for a newer
    landing still replaces it."""
    from scripts.swarm import fresh_proof

    store, key, asked = _Store(), fresh_proof.field_key(SLUG, SLUG), list[str]()

    def start(session: str) -> list[dict[str, Any]]:
        return fresh_proof.record(store, session, fresh_proof.STARTUP, LIVE_MS + 1)

    def lands(url: str) -> None:
        entry = {"slug": SLUG, "task": SLUG, "check": CHECK, "pr_url": url}
        store.hset(fresh_proof.PENDING, key, json.dumps(entry))

    def answer() -> bool:
        asked.append(CHECK)
        if len(asked) == 1:
            start("first")
            return False
        return len(asked) == 2

    def last() -> tuple[Any, Any]:
        receipt: dict[str, Any] = json.loads(store.hget(fresh_proof.RECEIPTS, key) or "{}")
        return receipt.get("session"), receipt.get("passed")

    found = fresh_proof.Runtime("o/r", "a" * 40, LIVE_MS)
    with (
        patch.object(fresh_proof, "CHECKS", {CHECK: answer}),
        patch.object(fresh_proof, "runtime", return_value=found),
        patch.object(fresh_proof, "contains", return_value=True),
        patch.object(fresh_proof.profile_chain, "bundle_roots", return_value=[]),
    ):
        lands(LANDING)
        late = start("second")
        held = late == [] and last() == ("first", True) and not store.hashes.get(fresh_proof.BUILDS)
        lands(f"{LANDING}0")
        start("third")
        return held and last() == ("third", False)
