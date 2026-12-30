from __future__ import annotations

import sys
from collections.abc import Callable
from itertools import batched
from typing import Any

from scripts.events.config import BusConfig
from scripts.hub import lease
from scripts.hub.registry import Reactor
from scripts.swarm import admission_view, readiness, swarm_priority
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import RedisStore, connect

INTERVAL_MS = 30_000
CLEARED = "finished-handoffs-cleared"


class HandoffRanking:
    def __init__(
        self,
        store: RedisStore | None = None,
        ledger: Any = None,
        source: readiness.Source | None = None,
        clock: lease.Clock = lease.wall_ms,
        view: admission_view.Narrow | None = None,
    ) -> None:
        self._store, self._ledger, self._source, self._clock = store, ledger, source, clock
        self._view = view
        self._due = 0

    def reactor(self) -> Reactor:
        return Reactor(
            "handoff-ranking", "swarm.*.handoff-ranking.requested", lambda _: None, singleton=True, poll=self.poll
        )

    def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
        now = self._clock()
        if now < self._due or not guard():
            return
        if self._store is None:
            if BusConfig.from_environ().backend == "memory":
                return
            self._store = connect()
        store = self._store
        ledger = self._ledger = self._ledger or LedgerClient(service=True)
        source = self._source = self._source or readiness.Source(store, ledger)
        view = self._view = self._view or admission_view.Narrow(lambda: store, ledger)
        for slug in source.slugs():
            if not guard():
                return
            try:
                config = store.config(slug)
                if config.state != "running":
                    continue
                if not self._clear_finished(slug, guard):
                    return
                if config.max_agents:
                    waiting = view.handoffs(slug, now)
                    if not guard():
                        return
                    swarm_priority.publish(store, slug, waiting, now)
            except (Exception, SystemExit) as exc:
                print(f"hub: handoff ranking refresh failed swarm={slug}: {type(exc).__name__}: {exc}", file=sys.stderr)
        self._due = now + INTERVAL_MS

    def _clear_finished(self, slug: str, guard: Callable[[], bool]) -> bool:
        store, ledger = self._store, self._ledger
        assert store is not None
        marker = store.key(slug, CLEARED)
        if store.redis.get(marker):
            return True
        for group in batched(store.handoff_envelope_tasks(slug), admission_view.HANDOFF_ROWS):
            if not guard():
                return False
            rows = ledger.tasks_where(slug, ids=list(group), states=("done",), fields=("state",))
            for row in rows:
                if not guard():
                    return False
                if row.get("state") == "done":
                    store.clear_handoff(slug, row["id"])
        if not guard():
            return False
        store.redis.set(marker, "1")
        return True
