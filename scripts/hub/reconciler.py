import json
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import replace
from typing import Any

from scripts.events.bus import Bus, StateEntry
from scripts.events.config import BIND_ENV, BusConfig
from scripts.events.envelope import Envelope
from scripts.events.factory import open_bus
from scripts.hive import execution_events, execution_stop, pod_owner, presence, reports
from scripts.hub import exit_holds, lease
from scripts.hub.lifecycle import UNANSWERED, Lifecycle
from scripts.hub.master_grants import MasterGrants
from scripts.hub.registry import Polled, Reactor
from scripts.storage.errors import StoreError, StoreSilent
from scripts.swarm import agent_reads, name_state, restore_parts
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError, connect

INTERVAL_MS = 300_000
LOOK_MS = presence.BEAT_SECONDS * 1000
BUCKET = "hub-reconciler"
CLAIMS = "spoke-work"
COMPLETED = "completed"
SKIPPED = "archived-not-looked-at"
PENDING_STOPS = "pending-stops"
HOLDING = ("claimed", "pr")


def _start(bus: Bus, slug: str, agent: AgentRecord) -> Envelope | None:
    key = execution_events.identity(slug, agent.name, agent.generation)
    return _started(slug, agent, bus.for_swarm(slug).state(execution_events.STARTS).get(key))


def _started(slug: str, agent: AgentRecord, entry: StateEntry | None) -> Envelope | None:
    """The start ``entry`` records for ``agent``, or None when it records none or another execution's."""
    raw = json.loads(entry.value) if entry else None
    if raw is None:
        return None
    event = Envelope.from_dict(raw)
    if not event.data.get("claim_key") or event.type != "execution.started":
        return None
    if (event.swarm, event.key, event.version, event.data.get("name"), event.data.get("task")) != (
        slug,
        agent.execution_id,
        agent.generation,
        agent.name,
        agent.task,
    ):
        return None
    return event


def hub_started(slug: str, agents: list[AgentRecord]) -> frozenset[str]:
    """The names among ``agents`` of those the hub admitted, whose hive recorded their start on a real bus, read in
    one call; none on the memory bus, where no start counts as recorded."""
    config = BusConfig.from_environ()
    if config.backend == "memory" or not agents:
        return frozenset()
    from nats.errors import ConnectionClosedError

    keys = [execution_events.identity(slug, agent.name, agent.generation) for agent in agents]
    try:
        with closing(open_bus(config)) as bus:
            entries = name_state.read_many(bus.for_swarm(slug).state(execution_events.STARTS), keys)
    except (TimeoutError, ConnectionClosedError) as error:
        raise StoreSilent(f"nats did not answer: {error}") from error
    return frozenset(
        agent.name for agent, entry in zip(agents, entries, strict=True) if _started(slug, agent, entry) is not None
    )


def legacy_agents(store: RedisStore, slug: str) -> list[AgentRecord]:
    agents = agent_reads.listed(store, slug)
    started = hub_started(slug, agents)
    return [agent for agent in agents if agent.name not in started]


def admitted_agents(store: Any, slug: str, legacy: list[AgentRecord]) -> list[AgentRecord]:
    """The agents of ``slug`` outside ``legacy``, the ``legacy_agents`` answer: those whose hive recorded their start
    on a real bus; none on the memory bus, where no start counts as recorded."""
    if BusConfig.from_environ().backend == "memory":
        return []
    kept = {agent.name for agent in legacy}
    return [agent for agent in agent_reads.listed(store, slug) if agent.name not in kept]


def stop_admitted(slug: str, agent: AgentRecord, reason: str, *, store: Any = None, bus: Bus | None = None) -> str:
    """Parks a member tick's stop for the hub or sends it through the supplied bus, closing only a bus it opens."""
    config = BusConfig.from_environ()
    if bus is None and config.backend == "memory":
        return execution_stop.UNKNOWN
    if bus is None and store is not None and os.environ.get(BIND_ENV) == "1" and agent.execution_id:
        held = json.dumps({"agent": agent.row(), "reason": reason, "forward": True})
        store.redis.hset(store.key(slug, PENDING_STOPS), agent.execution_id, held)
        return execution_stop.PENDING
    try:
        active = bus if bus is not None else open_bus(config)
        try:
            outcome = execution_stop.stop(active, slug, agent, reason)
        finally:
            if bus is None:
                active.close()
    except Exception as exc:
        outcome = f"{execution_stop.FAILED} ({type(exc).__name__}: {exc})"
    print(f"hub execution stop for {agent.name} in swarm {slug} after {reason}: {outcome}", file=sys.stderr)
    return outcome


def settled_admitted(slug: str, agent: AgentRecord) -> bool:
    """True when the hub lifecycle can no longer settle the exit of ``agent``: no hive recorded its start, or the start
    its hive recorded for its execution is ``execution_stop.settled``; false on the memory bus, for a start of another
    execution and when the bus cannot be read, which is said on stderr."""
    config = BusConfig.from_environ()
    if config.backend == "memory":
        return False
    try:
        bus = open_bus(config)
        try:
            event = execution_stop.started(bus, slug, agent.name, agent.generation)
            if event is None:
                return True
            return event.key == agent.execution_id and execution_stop.settled(bus, event)
        finally:
            bus.close()
    except Exception as exc:
        print(
            f"hub settled check for {agent.name} in swarm {slug} failed ({type(exc).__name__}: {exc})", file=sys.stderr
        )
        return False


def stop_dropped(store: Any, slug: str, agent: AgentRecord, reason: str) -> str:
    """Sends the execution stop for ``agent``, which the swarm dropped, through ``stop_admitted`` and answers it; a
    stop the bus refused waits in the swarm's pending stops for ``retry_stops`` unless the agent has no execution for
    a stop to reach."""
    outcome = stop_admitted(slug, agent, reason, store=store)
    if outcome.startswith(execution_stop.FAILED) and agent.execution_id:
        held = json.dumps({"agent": agent.row(), "reason": reason})
        store.redis.hset(store.key(slug, PENDING_STOPS), agent.execution_id, held)
    return outcome


def retry_stops(store: Any, slug: str, bus: Bus | None = None, guard: Callable[[], bool] = lambda: True) -> list[str]:
    """Retries pending stops through the supplied hub bus; member ticks leave their requests parked."""
    if bus is None and (BusConfig.from_environ().backend == "memory" or os.environ.get(BIND_ENV) == "1"):
        return []
    pending = store.key(slug, PENDING_STOPS)
    held = store.redis.hgetall(pending)
    return _resend(store, slug, pending, held, bus, guard) if held else []


def _resend(
    store: Any, slug: str, pending: str, held: dict[str, str], bus: Bus | None, guard: Callable[[], bool]
) -> list[str]:
    """Sends pending stops, retaining deliberate member requests for seated executions and failed deliveries."""
    seated = {agent.execution_id for agent in store.agents(slug)}
    actions: list[str] = []
    for execution, raw in held.items():
        if not guard():
            break
        stop = json.loads(raw)
        if execution in seated and not stop.get("forward"):
            store.redis.hdel(pending, execution)
            continue
        agent = AgentRecord(**stop["agent"])
        outcome = (
            stop_admitted(slug, agent, stop["reason"], bus=bus)
            if bus is not None
            else stop_dropped(store, slug, agent, stop["reason"])
        )
        actions.append(f"sent the {stop['reason']} stop for {agent.name} again: {outcome}")
        if outcome.startswith(execution_stop.FAILED):
            break
        store.redis.hdel(pending, execution)
    return actions


def event_slugs(store: RedisStore, skipped: dict[str, str] | None = None) -> list[str]:
    found: list[str] = []
    failures: list[Exception] = []
    read = 0
    for slug in store.slugs():
        try:
            refusal = restore_parts.refusal(store, slug)
        except (StoreError, OSError, SwarmError) as error:
            failures.append(error)
            if skipped is not None:
                skipped[slug] = f"swarm unavailable: {type(error).__name__}: {error}"
        else:
            read += 1
            if not refusal:
                found.append(slug)
    if failures and not read:
        raise failures[0]
    return found


def _unsettled(store: RedisStore, ledger: Any, slug: str, skipped: dict[str, str]) -> Iterator[AgentRecord]:
    """The executions whose exit can still change something: every live one, then the archived one of each agent that
    still holds a task. The swarm lists no agent of any other archived execution, so its exit gives nothing back. A
    ledger that does not answer or refuses leaves the archived ones out, which skipped then says with the reason. An
    exit without a text is a stop order, never the ledger's answer, and is raised again untouched.

    Of an agent with several archived executions only the newest is looked at, because the index of archived names holds
    no other. An older one whose exit was left half done is never settled here; the controller's tick opens its task
    once the swarm no longer lists the agent. A name has several only when a replacement kept it, 400 of 52,032 names
    in December 2026, none of them started within the week before."""
    live = store.execution_registry.live(slug)
    yield from live
    try:
        rows: list[dict[str, Any]] = ledger.tasks_where(slug, states=HOLDING, fields=("id", "claimed_by"))
    except (OSError, SwarmError, SystemExit) as exc:
        if isinstance(exc, SystemExit) and not isinstance(exc.code, str):
            raise
        skipped[slug] = f"{type(exc).__name__}: {exc}"
        return
    holders = {row["claimed_by"] for row in rows if row.get("claimed_by")} - {agent.name for agent in live}
    yield from store.execution_registry.newest(slug, sorted(holders))


def _fresh(report: dict[str, Any], event: Envelope, agent: AgentRecord, now: int) -> bool:
    """Whether ``report`` was observed after the agent's launch and its start event, within the last pass interval."""
    return max(agent.started_at, agent.launched_at, event.time, now - INTERVAL_MS) <= report["observed_at"] <= now


def _same(record: dict[str, Any], event: Envelope, agent: AgentRecord) -> bool:
    """Whether a hive report entry names the agent's swarm, name and generation."""
    return (record["slug"], record["name"], record["generation"]) == (event.swarm, agent.name, agent.generation)


def _exited(report: dict[str, Any] | None, event: Envelope, agent: AgentRecord, now: int) -> bool:
    if report is None or not _fresh(report, event, agent, now):
        return False
    observed = report["observed_at"]
    record = report["executions"].get(agent.execution_id)
    if record is not None:
        return _same(record, event, agent) and record["pane"]["state"] in execution_events.ENDED
    panes = report.get("pane_ids")
    if isinstance(panes, list) and bool(agent.pane_id) and agent.pane_id not in panes:
        return True
    launched = max(agent.started_at, agent.launched_at, event.time)
    hub_admitted = not agent.runtime_target
    return hub_admitted and observed - launched >= reports.STARTUP_MS and reports.unlisted(report, agent, launched)


def _unanswered(store: RedisStore, slug: str) -> list[str]:
    """The executions of ``slug`` whose exit an unanswered resume order holds."""
    last = [(record["execution"], record["holds"][-1]) for record in exit_holds.records(store, slug)]
    return [execution for execution, hold in last if hold["released_at"] is None and hold["check"] == UNANSWERED]


def _back(snapshots: dict[str, dict[str, Any]], since: int) -> bool:
    """Whether a hive reports a pod that started after ``since``, so that no agent it ran before can still run."""
    return any(
        part.get("started_at", 0) > since
        for report in snapshots.values()
        for part in (report, *report.get("pods", {}).values())
    )


def _live(report: dict[str, Any] | None, event: Envelope, agent: AgentRecord, now: int) -> bool:
    """Whether a hive report observed within this pass shows the agent's execution generation in a live pane, in the
    entries of the executions the hive hosts or, for a hub admitted agent, of those it was admitted to run."""
    if report is None or not _fresh(report, event, agent, now):
        return False
    hosted = report["executions"].get(agent.execution_id)
    if hosted is not None:
        return _same(hosted, event, agent) and hosted["pane"]["state"] in execution_events.LIVE
    admitted = report.get("admitted", {}).get(agent.execution_id)
    return (
        admitted is not None
        and admitted["generation"] == agent.generation
        and admitted["pane"]["state"] in execution_events.LIVE
    )


def _ending(
    lost: bool, report: dict[str, Any] | None, event: Envelope, agent: AgentRecord, now: int
) -> Envelope | None:
    if lost:
        data = {**event.data, "reason": "lost"}
        return replace(event, id=f"lost:{event.id}", type="execution.exited", time=now, cause=event.id, data=data)
    if report is None or not _exited(report, event, agent, now):
        return None
    time = report["observed_at"]
    return replace(event, id=f"exited:{event.id}", type="execution.exited", time=time, cause=event.id)


def _rebuilt(slug: str, agent: AgentRecord, hive: str, key: str, revision: int, task_generation: int) -> Envelope:
    return Envelope(
        id=f"started:{key}",
        type="execution.started",
        swarm=slug,
        entity="execution",
        key=agent.execution_id,
        version=agent.generation,
        time=max(agent.started_at, agent.launched_at),
        author=BUCKET,
        data={
            "task": agent.task,
            "task_generation": task_generation,
            "claim_key": key,
            "claim_revision": revision,
            "generation": agent.generation,
            "lane": agent.lane,
            "hive": hive,
            "name": agent.name,
            "pane_id": agent.pane_id,
            "harness": agent.harness,
            "account": agent.account,
            **pod_owner.field(agent.member),
        },
    )


class Reconciler(Polled):
    def __init__(
        self,
        bus: Bus,
        store: RedisStore | None = None,
        lifecycle: Lifecycle | None = None,
        clock: lease.Clock = lease.wall_ms,
        grants: MasterGrants | None = None,
    ) -> None:
        self._bus = bus
        self._grants = grants or MasterGrants(bus, None)
        self._state = bus.state(BUCKET)
        self._store = store
        self._lifecycle = lifecycle
        self._clock = clock
        self._looked = 0
        self._watching = self._watched = clock()
        self._quiet: dict[tuple[str, str], int] = {}
        self._held: dict[str, list[str]] = {}
        self._skip_causes: dict[str, set[str]] = {}

    def reactor(self) -> Reactor:
        return Reactor("reconciler", "swarm.*.reconcile.requested", lambda _: None, singleton=True, poll=self.poll)

    def poll(self, guard: Callable[[], bool] = lambda: True) -> None:
        """A pass every INTERVAL_MS, and one at the first look after a hive reported a pod started since the last pass.
        Every look, LOOK_MS apart, follows the resume orders that hold an exit. A look that failed or was left
        out starts the watch over: a hive reads as lost after an outage until its next beat."""
        if not guard():
            return
        entry = self._state.get(COMPLETED)
        now = self._clock()
        if now - self._watched >= 2 * LOOK_MS:
            self._watching = now
        completed = int(entry.value) if entry is not None else None
        due = completed is None or now >= completed + INTERVAL_MS
        if not due and now < self._looked + LOOK_MS:
            return
        self._looked = now
        if self._store is None:
            if BusConfig.from_environ().backend == "memory":
                return
            self._store = connect()
        snapshots = reports.Reports(self._store.redis).live()
        if due or _back(snapshots, completed or 0):
            try:
                self._pass(self._store, snapshots, entry, now, guard)
            finally:
                self._grants.sweep(self._store, guard)
        self._follow(self._store, now, guard)
        self._watched = now

    def _pass(
        self,
        store: RedisStore,
        snapshots: dict[str, dict[str, Any]],
        entry: StateEntry | None,
        now: int,
        guard: Callable[[], bool],
    ) -> None:
        self._lifecycle = self._lifecycle or Lifecycle(self._bus, store)
        skipped: dict[str, str] = {}
        for slug in event_slugs(store, skipped):
            if not self._reconcile(store, self._lifecycle, slug, snapshots, skipped, now, guard):
                return
        if not guard():
            return
        self._record_skipped(skipped, now)
        self._write(COMPLETED, str(now).encode(), entry)

    def _follow(self, store: RedisStore, now: int, guard: Callable[[], bool]) -> None:
        """Hand the lifecycle, at ``now``, each exit the last pass found held by an unanswered resume order, so an
        order its hive answered failed or left unanswered until its deadline gives its task to a fresh agent within
        one look. A swarm with no such exit costs no read, and one being restored is left alone."""
        lifecycle = self._lifecycle = self._lifecycle or Lifecycle(self._bus, store)
        for slug in [slug for slug, held in self._held.items() if held]:
            if restore_parts.refusal(store, slug):
                continue
            for execution in self._held[slug]:
                if not guard():
                    return
                agent = store.execution_registry.find(slug, execution)
                event = _start(self._bus, slug, agent) if agent is not None else None
                if agent is not None and event is not None:
                    lifecycle.follow(event, agent, now)
            self._held[slug] = _unanswered(store, slug)

    def _write(self, key: str, value: bytes, entry: StateEntry | None) -> None:
        if entry is None:
            self._state.create(key, value)
        else:
            self._state.update(key, value, entry.revision)

    def _record_skipped(self, skipped: dict[str, str], now: int) -> None:
        """Log each swarm whose archived executions this pass did not look at and keep since when, so a ledger that stays
        silent shows; a swarm whose ledger answered leaves the record."""
        entry = self._state.get(SKIPPED)
        held: dict[str, int] = json.loads(entry.value) if entry is not None else {}
        since = {slug: held.get(slug, now) for slug in skipped}
        self._skip_causes = {slug: causes for slug, causes in self._skip_causes.items() if slug in skipped}
        for slug, why in skipped.items():
            if why.startswith("swarm unavailable:"):
                causes = self._skip_causes.setdefault(slug, set())
                if why not in causes:
                    causes.add(why)
                    print(f"reconciler: swarm {slug}: {why}", file=sys.stderr, flush=True)
                continue
            print(
                f"reconciler: swarm {slug}: archived executions not looked at for {(now - since[slug]) // 60_000} minutes"
                f" ({why})",
                file=sys.stderr,
                flush=True,
            )
        if since != held:
            self._write(SKIPPED, json.dumps(since).encode(), entry)

    def _reconcile(
        self,
        store: RedisStore,
        lifecycle: Lifecycle,
        slug: str,
        snapshots: dict[str, dict[str, Any]],
        skipped: dict[str, str],
        now: int,
        guard: Callable[[], bool],
    ) -> bool:
        """One swarm of the pass, left alone as soon as it is being restored; False once the guard ends the pass."""
        if restore_parts.refusal(store, slug):
            return True
        retry_stops(store, slug, self._bus, guard)
        for agent in _unsettled(store, lifecycle.ledger, slug, skipped):
            if not guard():
                return False
            if restore_parts.refusal(store, slug):
                return True
            event = _start(self._bus, slug, agent) or self._restore(slug, agent, now)
            if event is None:
                continue
            hive = agent.hive or agent.runtime_target.get("host_id")
            if hive == event.data.get("hive"):
                self._settle(lifecycle, snapshots, hive, event, agent, now)
        exit_holds.release_dropped(store, slug, now)
        self._held[slug] = _unanswered(store, slug)
        return True

    def _settle(
        self,
        lifecycle: Lifecycle,
        snapshots: dict[str, dict[str, Any]],
        hive: str,
        event: Envelope,
        agent: AgentRecord,
        now: int,
    ) -> None:
        """Hand ``lifecycle`` the exit the hive shows for ``agent``, or release the agent's open exit hold while its
        hive report shows its pane live."""
        report = reports.judged(snapshots.get(hive), agent)
        ending = _ending(self._lost(event.swarm, hive, now), report, event, agent, now)
        if ending is not None:
            lifecycle.handle(ending)
        elif _live(report, event, agent, now):
            exit_holds.note(self._store, event.swarm, agent, "", now)

    def _lost(self, slug: str, hive: str, now: int) -> bool:
        """Whether the hive is lost: quiet at this pass and at one a full TTL or more before, with no failed look since,
        so a hive that lives but could not beat for a while is back before it is judged."""
        if not presence.lost(self._bus.for_swarm(slug), hive, now - presence.ROLL_MS):
            self._quiet.pop((slug, hive), None)
            return False
        return now - max(self._quiet.setdefault((slug, hive), now), self._watching) >= presence.TTL_MS

    def _restore(self, slug: str, agent: AgentRecord, now: int) -> Envelope | None:
        # Only spokes beat presence, so a hive without one launched by push and its executions stay with the tick.
        hive = agent.hive or agent.runtime_target.get("host_id")
        key = execution_events.identity(slug, agent.name, agent.generation)
        bus = self._bus.for_swarm(slug)
        if not hive or bus.state(presence.BUCKET).get(hive) is None or self._launching(bus, key, agent, now):
            return None
        row = self._lifecycle.ledger.task(slug, agent.task)
        if not row or row.get("state") not in {"claimed", "pr"} or row.get("claimed_by") != agent.name:
            return None
        claims = bus.state(CLAIMS)
        entry = claims.get(key)
        value = json.loads(entry.value) if entry else {}
        if "event" in value:
            event = Envelope.from_dict(value["event"])
        else:
            claimed = json.dumps({"owner": hive, **pod_owner.field(agent.member), "state": "claimed"}).encode()
            revision = entry.revision if entry else claims.create(key, claimed)
            event = _rebuilt(slug, agent, hive, key, revision, row.get("claim_generation", 0))
            value = {"state": "started", "claim_revision": revision, "event": event.to_dict()}
            claims.update(key, json.dumps(value).encode(), revision)
        execution_events.started(bus, event)
        return event

    def _launching(self, bus: Bus, key: str, agent: AgentRecord, now: int) -> bool:
        entry = bus.state(execution_events.STARTS).get(key)
        if entry is None:
            return False
        return json.loads(entry.value) is not None or now - max(agent.started_at, agent.launched_at) < INTERVAL_MS
