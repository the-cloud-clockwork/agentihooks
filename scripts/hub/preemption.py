"""Operator priority preemption for swarms on the events engine, which the legacy tick skips."""

import json
import os
import sys
import traceback
from collections.abc import Callable
from dataclasses import replace
from functools import cache
from typing import Any

from scripts.events import factory
from scripts.events.config import BusConfig
from scripts.hive import account_slots, placement, registry
from scripts.hive import admission as hive_admission
from scripts.hub import admission, admission_seats, lease, seat_recovery
from scripts.hub.registry import Reactor
from scripts.swarm import (
    capacity,
    dependency_branches,
    engine_migration,
    naming,
    offer_quota,
    preempt,
    readiness,
    stack,
    status,
)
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
        self._bucket: Any

    def __call__(self) -> Any:
        if self._bus is None:
            self._bus = factory.open_bus(BusConfig.from_environ())
            self._bucket = self._bus.state("account-slots")
        return self._bucket

    def accounts(self, hives: list[str]) -> list[str]:
        self()
        entries = self._bus.state("hive-slot-accounts").get_many([account_slots.key("hive", hive) for hive in hives])
        return sorted(
            {
                account_slots.key(harness, account)
                for entry in entries
                if entry is not None
                for harness, account in json.loads(entry.value).get("accounts", [])
            }
        )

    def close(self) -> None:
        if self._bus is not None:
            self._bus.close()


def _out_of_room(hive: dict[str, Any]) -> bool:
    """A hive with no fresh reading shows no room either, but it may have some."""
    return not hive["room"] and hive_admission.category(hive["refusal"]) != hive_admission.MISSING


def _crowded(store: Any, slug: str, admitter: admission.Admission) -> Callable[[str, dict[str, Any]], frozenset[str]]:
    """Names the live hives that admit a task when each is out of room, from one read of the hives for the pass."""

    @cache
    def hives() -> list[dict[str, Any]]:
        readable, unreadable = status.readable_hives(store)
        return [] if unreadable else readable

    def crowded(lane: str, task: dict[str, Any]) -> frozenset[str]:
        taking = [hive for hive in hives() if not admitter.refusal(slug, task, hive["id"])]
        return frozenset(hive["id"] for hive in taking) if all(map(_out_of_room, taking)) else frozenset()

    return crowded


def _safe(store: RedisStore, slug: str, now: int, holder: AgentRecord) -> bool:
    from scripts.hive.orders import DONE, CommandOrder, Orders

    if not holder.execution_id:
        return False
    hive = holder.hive or readiness.ROOT
    orders = Orders(store.redis)
    bucket = now // INTERVAL_MS

    def request(at: int) -> CommandOrder:
        return CommandOrder(
            f"work-state:{holder.execution_id}:{holder.generation}:{at}",
            "work_state",
            slug,
            holder.name,
            holder.execution_id,
            holder.generation,
        )

    answer = orders.command(hive, request(bucket))
    if answer is None:
        answer = orders.command_ack(hive, request(bucket - 1).id)
    if answer is None or answer.status != DONE:
        return False
    state = answer.work_state
    if not isinstance(state, dict):
        return False
    observed = state.get("observed_at")
    return (
        state.get("execution_id") == holder.execution_id
        and type(state.get("generation")) is int
        and state["generation"] == holder.generation
        and type(observed) is int
        and now - INTERVAL_MS <= observed <= now
        and state.get("known") is True
        and state.get("dirty") is False
        and state.get("unpushed") is False
    )


def _placement(store: Any, config: SwarmConfig, now: int, slots: _Slots) -> preempt.Placement:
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
            {**slot, "credit": int(_holds(holder, slot["harness"], slot["account"]))}
            for slot in seats
            if slot["cap"] is not None and slot["cap"] > 0 and account_fits(slot)
        ]
        return bool(credited) and admission_seats.available(
            credited, tuple(slot["harness"] for slot in credited), now, slots
        )

    admitter = admission.Admission(store)
    live: list[dict[str, Any]] | None = None
    origin: str | None = None

    def probe(lane: str, task: dict[str, Any]) -> str:
        nonlocal live
        if live is None:
            live = [record for record in registry.hives(store.redis) if registry.live(record, now)]
        refusals = [admitter.refusal(config.slug, task, record["id"]) for record in live]
        return "" if "" in refusals else f"no live hive takes {lane}"

    def pushed(task: dict[str, Any], holder: AgentRecord) -> int | None:
        nonlocal origin
        if origin is None:
            origin = stack.repo_key(engine_migration.repo_origin(store, config.slug))
        repository, branch = dependency_branches.delivery(task, origin, naming.plain(holder.name))
        written = dependency_branches.commits_ahead(repository, branch, now)
        if written is None:
            return now
        return min((at for at in written if at >= holder.started_at), default=None)

    return preempt.Placement(
        probe,
        eligible,
        pushed,
        crowded=_crowded(store, config.slug, admitter),
        safe=lambda holder: _safe(store, config.slug, now, holder),
    )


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
        self._due = self._notice_due = 0
        self._slots = _Slots()

    def reactor(self) -> Reactor:
        return Reactor("preemption", "swarm.*.preemption.requested", lambda _: None, singleton=True, poll=self.poll)

    def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
        now = self._clock()
        if now < min(self._due, self._notice_due) or not guard():
            return
        if self._store is None:
            if BusConfig.from_environ().backend == "memory":
                return
            self._store = connect()
        if self._source is None:
            self._source = readiness.Source(self._store, self._ledger or LedgerClient(service=True))
        slugs = list(self._source.slugs())
        self._slots = _Slots()
        try:
            try:
                store = self._store
                self._notice_due = seat_recovery.run(
                    store, slugs, now, self._slots, guard, lambda slug, agent: _safe(store, slug, now, agent)
                )
            except Exception:
                print("hub: empty seat notification failed", file=sys.stderr)
                traceback.print_exc()
                self._notice_due = now + seat_recovery.POLL_MS
            if now < self._due:
                return
            for slug in slugs:
                if not guard():
                    return
                try:
                    self._preempt(slug, now)
                except Exception:
                    print(f"hub: preemption swarm={slug} failed", file=sys.stderr)
                    traceback.print_exc()
            self._due = now + INTERVAL_MS
        finally:
            self._slots.close()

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
            _placement(self._store, config, now, self._slots),
            tick.claim_view,
        )
        for action in tick.skip_refused(preempt.run, slug, config, self._store, doc, now, seats):
            print(f"hub: preemption swarm={slug}: {action}", file=sys.stderr)
