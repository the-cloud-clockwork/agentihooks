"""Live check that a landed fix closes on its passed receipt once dev registers its check, though the running build lists
it nowhere, asked of the installed rule as a ledger write asks it, over one task held in memory."""

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

NEWER, WRONG = "made-by-a-newer-build", "registered-nowhere"


def holds() -> bool:
    """Whether the passed receipt closes it, while none, a failed one and a check dev lacks each leave it refused."""
    from scripts.swarm import fresh_proof, store
    from scripts.swarm.store import SwarmError

    commit = f"https://github.com/{fresh_proof.PACKAGE}/commit/{'a' * 40}"
    kept: dict[str, str] = {}

    def hget(name: str, key: str) -> str | None:
        return kept.get(name)

    def read(path: str) -> Any:
        if NEWER.replace("-", "_") in path:
            return {"type": "file"}
        raise SwarmError("gh: Not Found (HTTP 404)")

    memory = SimpleNamespace(hget=hget)

    def refusal(check: str, **receipt: Any) -> str:
        row = {"id": "probe", "change": "fix", "pr_url": commit, fresh_proof.FIELD: check}
        good = {"check": check, "pr_url": commit, "started_ms": 2, "published_ms": 1}
        kept[fresh_proof.RECEIPTS] = json.dumps({**good, **receipt} if receipt else {})
        with fresh_proof.landings_kept(fresh_proof.ask_landings("probe", [row])):
            return fresh_proof.require(memory, "probe", row, landing=fresh_proof.kept_landing)

    with (
        patch.object(fresh_proof, "served", return_value=frozenset()),
        patch.object(fresh_proof, "landed_checks", return_value=()),
        patch.object(fresh_proof, "_github_landing", return_value=None),
        patch.object(fresh_proof, "_read", side_effect=read),
        patch.dict(fresh_proof.ON_DEV, clear=True),
        patch.object(store, "connect", return_value=SimpleNamespace(redis=memory)),
    ):
        closed = refusal(NEWER, passed=True)
        waiting = (refusal(NEWER), refusal(NEWER, passed=False))
        wrong = refusal(WRONG, passed=True)
    return not closed and all(fresh_proof.UNBUILT in text for text in waiting) and fresh_proof.NOWHERE in wrong
