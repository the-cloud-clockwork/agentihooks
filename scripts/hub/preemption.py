"""Operator priority preemption for swarms on the events engine, which the legacy tick skips."""

import sys
import traceback
from collections.abc import Callable
from typing import Any, cast

from scripts.events.config import BusConfig
from scripts.hive import placement, registry
from scripts.hub import admission_seats, lease
from scripts.hub.registry import Reactor
from scripts.swarm import offer_quota, preempt, readiness
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, connect

# The legacy tick cadence: a waiting task is asked for only on the pass after the one that first saw it waiting.
INTERVAL_MS = 60_000


def _placement(store: RedisStore, config: SwarmConfig, now: int) -> preempt.Placement:
    records: dict[str, Any] = {}

    def eligible(lane: str, task: dict, holder: AgentRecord) -> bool:
        hive = holder.hive or readiness.ROOT
        if hive not in records:
            record: Any = registry.show(store.redis, hive)
            records[hive] = record or {}
        record = records[hive]
        if record.get("draining") == placement.YES or not readiness.placeable(
            task, hive, lambda: record.get("capabilities", [])
        ):
            return False
        harnesses = offer_quota.permitted(config, lane, task)
        if not harnesses:
            return False
        slots: list[dict[str, Any]] = record.get("slots") or []
        if not slots:
            return True
        credited = [
            {
                **slot,
                "cap": slot["cap"] + int((slot["harness"], slot["account"]) == (holder.harness, holder.account)),
            }
            for slot in slots
            if slot["harness"] in harnesses and slot["cap"] is not None and slot["cap"] > 0
        ]
        return bool(credited) and admission_seats.available(hive, credited, harnesses, now)

    return preempt.Placement(eligible)


class Preemption:
    def __init__(
        self,
        store: RedisStore | None = None,
        ledger: LedgerClient | None = None,
        clock: lease.Clock = lease.wall_ms,
        source: "readiness.Source | None" = None,
    ) -> None:
        self._store, self._ledger, self._clock = store, ledger, clock
        self._source = source
        self._due = 0

    def reactor(self) -> Reactor:
        return Reactor("preemption", "swarm.*.preemption.requested", lambda _: None, singleton=True, poll=self.poll)

    def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
        now = self._clock()
        if now < self._due or not guard():
            return
        if self._store is None:
            if BusConfig.from_environ().backend == "memory":
                return
            self._store = connect()
        if self._source is None:
            self._source = readiness.Source(self._store, self._ledger or LedgerClient(service=True))
        for slug in self._source.slugs():
            if not guard():
                return
            try:
                self._preempt(slug, now)
            except Exception:
                print(f"hub: preemption swarm={slug} failed", file=sys.stderr)
                traceback.print_exc()
        self._due = now + INTERVAL_MS

    def _preempt(self, slug: str, now: int) -> None:
        from scripts.swarm import tick

        config = self._store.config(slug)
        if config.state != "running":
            return
        doc = self._source.state(slug)
        rows = {task["id"]: task for task in doc["tasks"]}
        seats = preempt.Seats(
            rows,
            tick._ended,
            tick._current_owner,
            tick.ready_in_order,
            _placement(cast(RedisStore, self._store), config, now),
            tick.claim_view,
        )
        for action in tick.skip_refused(preempt.run, slug, config, self._store, doc, now, seats):
            print(f"hub: preemption swarm={slug}: {action}", file=sys.stderr)
