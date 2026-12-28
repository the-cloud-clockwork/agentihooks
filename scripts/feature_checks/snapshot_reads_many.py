"""Live check that a work ledger snapshot reads many state keys and many claims in few requests, played on a made up
server. No connection is opened."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

KEYS = 1_000


def _keys_read() -> bool:
    """Whether KEYS listed keys come back whole and in order from one bounded read, none of them asked for by itself."""
    from scripts.drills import work_sources
    from scripts.events import nats_batch

    names = [f"state.{number}" for number in range(KEYS)]
    runs: list[int] = []

    async def many(js: Any, stream: str, subjects: list[str], rate: int = 0) -> dict[str, nats_batch.Last]:
        runs.append(len(subjects) if rate else 0)
        return {name: nats_batch.Last(name.encode(), {}, 1) for name in subjects}

    async def singly(js: Any, stream: str, subjects: list[str]) -> list[nats_batch.Last | None]:
        return [nats_batch.Last(b"", {}, 1) for _ in subjects]

    with (
        patch.object(work_sources, "listed", new=AsyncMock(return_value=(dict.fromkeys(names, 1), KEYS))),
        patch.object(nats_batch, "last_per_subject", new=many),
        patch.object(nats_batch, "one_by_one", new=singly),
    ):
        found = asyncio.run(work_sources.latest(object(), "probe"))
    return list(found) == names and runs == [KEYS]


def _claims_read() -> bool:
    """Whether the claims come from one batch and none is asked for by itself."""
    from scripts.drills import work_sources
    from scripts.swarm.store import PREFIX

    redis = MagicMock()
    redis.scan_iter.return_value = [f"{PREFIX}:probe:claim:{name}" for name in ("one", "one:generation", "two")]
    redis.pipeline.return_value.__enter__.return_value.execute.return_value = ["first", "3", None, None]
    redis.hgetall.return_value = {}
    records, _ = work_sources.redis_tasks(redis, "probe", [])
    read = [(row["key"], row["owner"], row["generation"]) for row in records]
    return read == [("one", "first", 3)] and not redis.get.called


def told() -> bool:
    return _keys_read() and _claims_read()
