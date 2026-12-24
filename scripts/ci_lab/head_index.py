"""The live grades of each commit: a set of runs per head, `agentihooks-ci:head:<head>`, so the grades of one commit are
found without reading a grade of another."""

import json
from collections.abc import Mapping
from typing import Any

from scripts.ci_lab.store import PREFIX

__all__ = ["HEADS", "HeadIndex"]

HEADS = f"{PREFIX}head:"


class HeadIndex:
    """The live runs of each head, kept beside the live set and the origins hash that names each run's head."""

    def __init__(self, client: Any, live: str, origins: str) -> None:
        self.client = client
        self.live = live
        self.origins = origins

    def runs(self, head: str) -> set[str]:
        """Return the live runs of a head."""
        return self.client.smembers(HEADS + head)

    def join(self, run: str, head: str, origin: str, lane: str) -> None:
        """Make a stored grade live in one transaction: its origin, its place in the live set and its head's set, and
        its lane's latest run."""
        with self.client.pipeline() as pipe:
            pipe.hset(self.origins, run, origin)
            pipe.sadd(self.live, run)
            pipe.sadd(HEADS + head, run)
            pipe.set(lane, run)
            pipe.execute()

    def leave(self, pipe: Any, run: str) -> None:
        """Queue a run's exit from the live set and from the set of the head its origin names; a run with no origin
        recorded leaves the live set alone."""
        origin = self.client.hget(self.origins, run)
        pipe.srem(self.live, run)
        if origin is not None:
            pipe.srem(HEADS + json.loads(origin)["head"], run)

    def backfill(self, origins: Mapping[str, Mapping[str, Any]]) -> None:
        """Index the live runs by the origins given, outside a transaction, which on NATS changes 1,000 records at
        most."""
        pipe = self.client.pipeline(transaction=False)
        for run, origin in origins.items():
            pipe.sadd(HEADS + origin["head"], run)
        pipe.execute()
