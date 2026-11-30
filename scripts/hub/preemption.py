"""Operator priority preemption for swarms on the events engine, which the legacy tick skips."""

import os
import sys
import traceback
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from scripts.events import factory
from scripts.events.config import BusConfig
from scripts.hive import placement, registry
from scripts.hub import admission_seats, lease
from scripts.hub.registry import Reactor
from scripts.swarm import capacity, offer_quota, preempt, readiness
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, connect

# The legacy tick cadence: a waiting task is asked for only on the pass after the one that first saw it waiting.
INTERVAL_MS = 60_000


def _holds(holder: AgentRecord, harness: str, account: str) -> bool:
    return harness == holder.harness and placement.account_key(account) == placement.account_key(holder.account)


class _Slots:
    """The account slots bucket of one preemption pass, opened on its first read and closed with the pass."""

    def __init__(self) -> None:
        self._bus: Any = None
        self._bucket: Any = None

    def __call__(self) -> Any:
        if self._bus is None:
            self._bus = factory.open_bus(BusConfig.from_environ())
            self._bucket = self._bus.state("account-slots")
        return self._bucket

    def close(self) -> None:
        if self._bus is not None:
            self._bus.close()


def _eligible(
    store: Any, config: SwarmConfig, now: int, slots: _Slots
) -> Callable[[str, dict[str, Any], AgentRecord], bool]:
    records: dict[str, Any] = {}
    environ = dict(os.environ)
    accounts: list[capacity.Account] | None = None

    def eligible(lane: str, task: dict[str, Any], holder: AgentRecord) -> bool:
        hive = holder.hive or readiness.ROOT
        if hive not in records:
            record: Any = registry.show(store.redis, hive)
            records[hive] = record or {}
        record = records[hive]
        if record.get("draining") == placement.YES or not readiness.placeable(
            task, hive, readiness.declared(store, hive)
        ):
            return False
        seats: list[dict[str, Any]] = record.get("slots") or []
        if not seats:
            return bool(offer_quota.permitted(config, lane, task))

        def account_fits(slot: dict[str, Any]) -> bool:
            nonlocal accounts
            if accounts is None:
                accounts = offer_quota.accounts(environ, now / 1_000, redis=store.redis)
            rows = [
                replace(row, sessions=max(0, row.sessions - int(_holds(holder, row.harness, row.name))))
                for row in accounts
                if row.harness == slot["harness"]
                and placement.account_key(row.name) == placement.account_key(slot["account"])
            ]
            return bool(offer_quota.available(config, lane, task, rows, environ))

        credited = [
            {**slot, "cap": slot["cap"] + int(_holds(holder, slot["harness"], slot["account"]))}
            for slot in seats
            if slot["cap"] is not None and slot["cap"] > 0 and account_fits(slot)
        ]
        return bool(credited) and admission_seats.available(
            hive, credited, tuple(slot["harness"] for slot in credited), now, slots
        )

    return eligible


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
        slots = _Slots()
        seats = preempt.Seats(
            rows,
            tick._ended,
            tick._current_owner,
            tick.ready_in_order,
            preempt._places,
            tick.claim_view,
            eligible=_eligible(self._store, config, now, slots),
        )
        try:
            for action in tick.skip_refused(preempt.run, slug, config, self._store, doc, now, seats):
                print(f"hub: preemption swarm={slug}: {action}", file=sys.stderr)
        finally:
            slots.close()
