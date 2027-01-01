"""Live check that landings only GitHub can judge never use up a merge pass, asked of the installed merge pass with
GitHub, the store and the ledger answered from memory."""

from typing import Any
from unittest.mock import patch

BUDGET, COST = 60.0, 8.0


class Store:
    def __init__(self) -> None:
        self.redis = self
        self.values: dict[str, str] = {}

    def key(self, slug: str, *suffix: str) -> str:
        return ":".join((slug, *suffix))

    def delete(self, key: str) -> None:
        self.values.pop(key, None)

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.values[key] = value

    def hget(self, name: str, key: str) -> str | None:
        return None

    def hset(self, name: str, key: str, value: str) -> None:
        self.values[f"{name}:{key}"] = value

    def hdel(self, name: str, key: str) -> None:
        self.values.pop(f"{name}:{key}", None)


def _unread(url: str) -> None:
    return None


def holds() -> bool:
    """Whether a row behind ten slow landings has its turn in the first pass, before any of them is asked about, at most
    half of the budget goes to them, and each is asked about once within some passes."""
    from scripts.swarm import fresh_proof, merge_queue, naming, ready
    from scripts.swarm import store as stores
    from scripts.tick.deadline import Deadline

    now = [0.0]
    seen: list[str] = []
    slug = naming.build("engineer", "abc123", 1)
    memory, kept = Store(), Store()
    shas = [f"{number:040x}" for number in range(10)]
    rows: dict[str, dict[str, Any]] = {
        sha: {
            "id": sha,
            "state": "open",
            "awaiting": fresh_proof.FRESH,
            fresh_proof.FIELD: "fresh-receipt-rule",
            "pr_url": f"https://github.com/{fresh_proof.PACKAGE}/commit/{sha}",
        }
        for sha in shas
    }
    rows["other"] = {"id": "other", "state": "open"}

    def rest(path: str, run: Any) -> dict[str, Any]:
        now[0] += COST
        seen.append(path.partition("/commits/")[2][:40])
        return {"files": [{"filename": "runtime.json"}]}

    def redraft(run: ready.Pass, row: dict[str, Any]) -> list[str]:
        seen.append(row["id"])
        return []

    def play() -> None:
        run = ready.Pass(memory, slug, object(), _unread, _unread, 0)
        ready.merge_pass(run, rows, Deadline(now[0] + BUDGET, lambda: now[0]))

    with (
        patch.object(stores, "shared_client", return_value=kept),
        patch.object(merge_queue, "rest", rest),
        patch.object(ready, "_redraft", redraft),
    ):
        play()
        first = seen[:1] == ["other"] and 0.0 < now[0] <= BUDGET / 2
        for _ in shas:
            play()
    return first and [name for name in seen if name != "other"] == shas
