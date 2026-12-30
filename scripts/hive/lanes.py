"""Eng, ci and plan lane spokes a hive runs for every swarm on the events engine; the hub admits each offer taken."""

import itertools
import os
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any

from scripts import mcp_daemon, seat_priority, serena_router_daemon, session_bands
from scripts.events import nkey
from scripts.events.bus import calls_within
from scripts.events.config import BACKEND_ENV, DEFAULT_BACKEND, URL_ENV
from scripts.events.envelope import Envelope
from scripts.hive import (
    account_slots,
    admission,
    execution_stop,
    headroom,
    lane_places,
    launch_steps,
    nats_grant,
    placement,
    pod_identity,
    pod_owner,
    presence,
    registry,
    reports,
    starts,
    workstation,
)
from scripts.hive.spoke import Committed, SlotsLeft, Spoke, SpokeConfig
from scripts.scheduler.process_timer import wait as scheduled_wait
from scripts.swarm import agent_lists, expert_launch, expert_lineage, lease, readable_swarms, readiness, seat_classes
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.probe import ROOT
from scripts.swarm_v2.runtime.base import SpawnRequest

LANES = ("eng", "ci", "review", "plan")
EXCLUDED_ENV = "HIVE_EXCLUDED"
TAKE_MS = workstation.TAKE_MS
IDLE_S = workstation.IDLE_S
RETRY_S = 30.0


class LaneTasks:
    def __init__(self, bus, hive: str, configs: Callable[[str], object]):
        self.bus, self.hive, self.configs = bus, hive, configs

    def _ask(self, op: str, event: Envelope, **fields: Any) -> Any:
        ask = account_slots.asker(self.bus.for_swarm(event.swarm), event.swarm, self.hive)
        request = {
            "op": op,
            "hive": self.hive,
            "task": event.key,
            "lane": event.data["lane"],
            "generation": event.version,
            **fields,
            **pod_identity.own(),
        }
        return ask(request)

    def request(self, event: Envelope) -> SpawnRequest | None:
        try:
            admitted = self._ask("admit", event)
        except TimeoutError as error:
            raise admission.Unanswered(str(error)) from error
        if admitted is None:
            return None
        if admitted.get(admission.HELD) == admission.ADMITTING:
            raise admission.Unanswered(admission.ADMITTING)
        if admission.HELD in admitted:
            raise admission.Held(admitted[admission.HELD], admitted.get(admission.WAIT_MS, 0))
        launch_steps.mark("admit")
        session_bands.adopt_ceiling(os.environ, admitted)
        config = self.configs(event.swarm)
        if config.repo_origin:
            config = replace(config, repo=config.repo_origin)
        launch_steps.mark("config")
        task = placed(event.swarm, admitted["task"])
        launch_steps.mark("workspace")
        if not serena_router_daemon.ensure():
            raise RuntimeError("spawn unavailable: serena")
        launch_steps.mark("serena")
        mcp_daemon.ensure()
        launch_steps.mark("mcp")
        return SpawnRequest(config, event.data["lane"], admitted["name"], task)

    def reopen(self, event: Envelope, refused: str = "") -> None:
        self._ask("reopen", event, **({"refused": refused} if refused else {}))

    def dead_lettered(self, event: Envelope) -> None:
        self._ask("reopen", event, dead=True)

    def failed(self, event: Envelope, harness: str, reason: str) -> None:
        self._ask("failed", event, harness=harness, reason=reason)

    def launched(self, event: Envelope, placed: Any) -> None:
        fields = (*account_slots.LAUNCH_DECISION, *account_slots.LAUNCH_PLACEMENT)
        decision = {field: getattr(placed, field) for field in fields if hasattr(placed, field)}
        self._ask("launched", event, launch=decision)  # pyright: ignore[reportUnknownMemberType]


def placed(slug: str, task: dict[str, Any]) -> dict[str, Any]:
    """The admitted task with its work folder written on this hive from the files the hub carried, as legacy hive
    orders did before a launch."""
    from scripts.hive import orders
    from scripts.swarm_ledger import ledger_workspace

    if not task.get("workspace"):
        return task
    folder = ledger_workspace.materialize(slug, task["id"], task.get(orders.SEEDS) or {})
    return {**task, "workspace": str(folder)}


def lanes(excluded: str | None) -> tuple[str, ...]:
    left_out = excluded.split(",") if excluded else ()
    return tuple(lane for lane in LANES if lane not in left_out)


def fit(store: Any, hive: str) -> Callable[[Envelope], bool]:
    """Offers this hive may not take stay in the queue; its declared capabilities are read only for needs."""
    capabilities = readiness.declared(store, hive)
    return lambda event: readiness.fits(event, hive, capabilities)


class InScope:
    """A swarm store that lists only the swarms the hive's bus credential is scoped to."""

    def __init__(self, store: Any, swarms: frozenset[str]) -> None:
        self._store, self._swarms = store, swarms

    def slugs(self) -> list[str]:
        return [slug for slug in self._store.slugs() if slug in self._swarms]

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)


def scope(credentials: str | None) -> frozenset[str] | None:
    """The swarms the hive's bus credential is scoped to; None without a credential or with an unscoped one."""
    if credentials is None:
        return None
    claims: Mapping[str, Mapping[str, list[str]]] = nkey.claims(nkey.parse_creds(credentials)[0])["nats"]
    return nats_grant.granted_swarms(claims)


def scoped(store: Any, credentials: str | None) -> Any:
    """The store the hive serves: every swarm without a credential or with an unscoped one, else only its swarms."""
    swarms = scope(credentials)
    return store if swarms is None else InScope(store, swarms)


def swarm_room(
    store: Any, slug: str, launching: str | None, agents: Callable[[str], list[Any]] | None = None
) -> tuple[int, int]:
    ceiling = store.config(slug).max_agents
    if not ceiling:
        return 0, 0
    return len(swarm_members(store, slug, agents) - {launching}), ceiling


def _works(agent: Any) -> bool:
    return agent.state not in TERMINAL_STATES


def swarm_members(store: Any, slug: str, agents: Callable[[str], list[Any]] | None = None) -> frozenset[str]:
    from scripts.swarm import hash_pages
    from scripts.swarm.local_slots import PENDING_MS

    members = {agent.name for agent in (agents or store.agents)(slug) if _works(agent)}
    redis = getattr(store, "redis", None)
    if redis is not None:
        pending = hash_pages.fields(redis, store.key(slug, "successor-admission:total"))
        now = int(time.time() * 1000)
        members.update(name for name, at in pending.items() if now - int(at) < PENDING_MS)
    return frozenset(members)


class HiveCount:
    """The hive's live workers against the max agents of its record, counted as the hub admission counts them, from one
    agent list per swarm that the lanes of a pass share; a launch lists its swarm again."""

    def __init__(self, store: Any, hive: str) -> None:
        self.store, self.hive = store, hive
        self._held_for_expert = False
        self.renew()

    def renew(self) -> None:
        self._agents: dict[str, list[Any]] = {}
        self._history: dict[str, list[dict[str, Any]]] = {}
        self._slugs: list[str] | None = None
        self._record: dict[str, Any] | None = None
        self._waiting: list[tuple[str, str]] | None = None

    def slugs(self) -> list[str]:
        if self._slugs is None:
            self._slugs = list(self.store.slugs())
        return self._slugs

    def agents(self, slug: str) -> list[Any]:
        if slug not in self._agents:
            self._agents[slug] = self.store.agents(slug)
        return self._agents[slug]

    def swarm_room(self, slug: str, launching: str) -> tuple[int, int]:
        if launching:
            self._agents.pop(slug, None)
            self._history.pop(slug, None)
        return swarm_room(self.store, slug, launching, self.agents)

    def history(self, slug: str) -> list[dict[str, Any]]:
        if slug not in self._history:
            self._history[slug] = lane_places.history(self.store, slug)
        return self._history[slug]

    def places(self, slug: str, lane: str) -> lane_places.Places:
        """The places of the swarm's lane, counted as the hub claim counts them."""
        rows = partial(self.history, slug)
        return lane_places.read(self.store, slug, lane, self.agents(slug), registry.wall_ms(), "", rows)

    def left(self, measured: dict[str, Any] | None) -> SlotsLeft | None:
        record = self._recorded()
        cap = record.get("max_agents")
        waits = self._expert_waits()
        live = self._live(measured) if cap is not None or waits else 0
        free = self._free(live, cap, bool(waits))
        detail = "the last measured room of the hive is kept for a waiting expert"
        held = False
        if free is None:
            left = None
        else:
            kept = registry.slots_kept(record, registry.wall_ms()) if self.hive == ROOT else 0
            root_only, other = (self._beside_experts(free - each, waits) for each in (0, kept))
            held = root_only == 0 and free > 0
            shown = (
                f"max agents is {cap} on the hive"
                if cap is not None and cap < 1
                else f"{live} of {cap} agents on the hive"
            )
            left = SlotsLeft(root_only, other, detail if held else shown)
        if held and not self._held_for_expert:
            print(f"hive {self.hive}: {detail}", file=sys.stderr)
        self._held_for_expert = held
        return left

    def _free(self, live: int, cap: int | None, waiting: bool) -> int | None:
        free = None if cap is None else max(0, cap - live)
        reading = headroom.read(self.store.redis, self.hive, lease.now_ms(self.store)) if waiting else None
        if reading is not None:
            room = admission.room(
                reading,
                live,
                admission.pending(self.store.redis, self.hive),
                cap,
                first=placement.first(expert_launch.LANE, self._recorded()),
            ).room
            free = room if free is None else min(free, room)
        return free

    def _recorded(self) -> dict[str, Any]:
        if self._record is None:
            redis = getattr(self.store, "redis", None)
            self._record = (registry.show(redis, self.hive) if redis is not None else None) or {}
        return self._record

    def _live(self, measured: dict[str, Any] | None) -> int:
        listed = agent_lists.everywhere(self.slugs(), self.agents)
        agents = listed.agents
        hosts = {self.hive, ""} if self.hive == ROOT else {self.hive}
        live = sum(_works(agent) and agent.hive in hosts for agent in agents)
        live += agent_lists.unlisted(self.store.redis, self.hive, listed, self._recorded().get("max_agents") or 0)
        return max(live, reports.sessions_among(agents, self.hive, measured)) if self.hive == ROOT else live

    def _expert_waits(self) -> tuple[seat_priority.Wait, ...]:
        record = self._recorded()
        if not (record.get(registry.EXPERT_ROOM) or {}).get("count"):
            return ()
        now = registry.wall_ms()
        marked = registry.slots_kept(record, now, registry.EXPERT_ROOM)
        return tuple(
            seat_priority.Wait(seat_priority.Request(f"{slug}/{name}", "expert", hive=self.hive), now, "")
            for index, (slug, name) in enumerate(self._experts())
            if index < marked or expert_lineage.hold_runs(self.store, slug, name, self.hive, now)
        )

    def _beside_experts(self, free: int, waits: tuple[seat_priority.Wait, ...]) -> int:
        result = seat_priority.decide(
            seat_priority.Request("hive-spoke", "eng"),
            seat_priority.Room(f"hive:{self.hive}", max(0, free), 0, waits=waits),
        )
        return max(0, free) if result.allowed else 0

    def _experts(self) -> list[tuple[str, str]]:
        """The running expert lineages of every swarm without a live expert, none on a hive that takes no expert."""
        if self._waiting is None:
            record = {"id": self.hive, **self._recorded()}
            slugs = self.slugs() if placement.hosts(expert_launch.LANE, record) else ()
            slugs = [slug for slug in slugs if seat_classes.takes(self.store.config(slug), expert_launch.LANE, record)]
            self._waiting = [
                (slug, lineage.id)
                for slug, agents in agent_lists.everywhere(slugs, self.agents).rows.items()
                for lineage in expert_lineage.on_hive(
                    self.store, expert_lineage.waiting(self.store, slug, agents), self.hive
                )
            ]
        return self._waiting


def spokes(store: Any, bus: Any, runtime: Any, hive: str, taken: Iterable[str], held: dict) -> list[Spoke]:
    current = []
    committed = next((built.committed for built in held.values() if built.committed), None) or Committed()
    committed.count = committed.count or HiveCount(store, hive)
    committed.count.renew()
    for slug, config in readable_swarms.configs(store).items():
        for lane in taken:
            if (slug, lane) not in held:
                tasks = LaneTasks(bus, hive, store.config)
                spoke_config = SpokeConfig(
                    config,
                    lane,
                    hive,
                    fit=fit(store, hive),
                    committed=committed,
                    swarm_room=partial(committed.count.swarm_room, slug),
                    alone=partial(pod_owner.alone, getattr(store, "redis", None), hive),
                    slots_left=committed.count.left,
                    places=partial(committed.count.places, slug, lane) if lane_places.HOLDS else None,
                )
                held[slug, lane] = Spoke(spoke_config, bus, runtime, tasks, view=lambda: None)
                queue = readiness.queue_name(slug, lane)
                print(f"hive spoke for swarm {slug} lane {lane} takes {queue}", file=sys.stderr)
            current.append(held[slug, lane])
    committed.spokes = current
    return current


def run_once(store, bus, runtime, hive: str, taken: Iterable[str], timeout_ms: int, held: dict) -> list[str]:
    return [spoke.poll(timeout_ms) for spoke in spokes(store, bus, runtime, hive, taken, held)]


def stop_once(store: Any, bus: Any, runtime: Any, hive: str, held: dict[str, execution_stop.Stopper]) -> list[str]:
    """Honors every execution stop the hub addressed to this hive in each events swarm, draining or not."""
    outcomes: list[str] = []
    for slug in readiness.Source(store).slugs():
        if slug not in held:
            held[slug] = execution_stop.Stopper(bus, slug, hive, runtime)
            held[slug].redis = getattr(store, "redis", None)
        outcomes += held[slug].poll()
    return outcomes


def draining(store: Any, hive: str) -> bool:
    """True while the hive record or this pod's member of the hive says draining; a store without Redis has no hive
    record."""
    redis = getattr(store, "redis", None)
    if redis is None:
        return False
    record: dict[str, Any] = registry.show(redis, hive) or {}
    member = record.get("members", {}).get(registry.member_name(), {})
    return "yes" in (record.get("draining"), member.get("draining"))


def beat(store: Any, bus: Any, hive: str) -> None:
    """A draining hive polls no spoke but keeps beating presence on every events swarm, so the hub never judges its
    running executions lost."""
    for slug in readiness.Source(store).slugs():
        presence.beat(bus.for_swarm(slug), hive, presence.now_ms())


def run(
    store: Any,
    bus: Any,
    runtime: Any,
    hive: str,
    taken: Iterable[str],
    wait: Callable[[float], object] = scheduled_wait,
    passes: Iterable[int] | None = None,
) -> None:
    held: dict = {}
    stoppers: dict[str, execution_stop.Stopper] = {}
    for _ in itertools.count() if passes is None else passes:
        stop_once(store, bus, runtime, hive, stoppers)
        if draining(store, hive):
            beat(store, bus, hive)
            wait(IDLE_S)
        elif "started" not in run_once(store, bus, runtime, hive, taken, TAKE_MS, held):
            wait(IDLE_S)


def _loop(environ: Mapping[str, str]) -> None:
    from scripts.events import factory
    from scripts.events.config import BusConfig
    from scripts.swarm import commands
    from scripts.swarm.runtime import worker_runtime
    from scripts.swarm.store import connect
    from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

    config = replace(BusConfig.from_environ(environ), provision=False)
    bus = factory.open_bus(config)
    try:
        runtime = LocalHerdrRuntime(worker_runtime())
        run(scoped(connect(), config.credentials), bus, runtime, commands.hive_id(), lanes(environ.get(EXCLUDED_ENV)))
    finally:
        bus.close()


def _serve(
    environ: Mapping[str, str],
    wait: Callable[[float], object] = scheduled_wait,
    sleep: Callable[[float], object] = time.sleep,
) -> None:
    while True:
        try:
            _loop(environ)
        except Exception:
            _stopped(sys.exception())
            _retry_wait(wait, sleep)


def _retry_wait(wait: Callable[[float], object], sleep: Callable[[float], object]) -> None:
    try:
        wait(RETRY_S)
    except Exception:
        _wait_failed(sys.exception())
        sleep(RETRY_S)


def _stopped(exc: BaseException | None) -> None:
    print(f"hive lane spokes stopped ({type(exc).__name__}: {exc}); starting again", file=sys.stderr)


def _wait_failed(exc: BaseException | None) -> None:
    print(f"hive lane spokes retry wait failed ({type(exc).__name__}: {exc}); sleeping instead", file=sys.stderr)


@dataclass
class _Beats:
    """What the presence beats keep when their connection opens again: the swarms last read, and when the running beat
    started."""

    slugs: list[str] = field(default_factory=list[str])
    started: float = 0.0

    def limit(self) -> AbstractContextManager[None]:
        return calls_within(self.started + presence.BEAT_LIMIT_S - time.monotonic())

    def rest(self) -> float:
        return max(0.0, self.started + presence.BEAT_SECONDS - time.monotonic())


def _present(
    environ: Mapping[str, str], serving: Callable[[], bool], wait: Callable[[float], object] = time.sleep
) -> None:
    """Beats the hive's presence while ``serving``, apart from the lane loop, which one launch, poll or wait can hold
    past the presence TTL. The calls of one beat share one limit, so a silent store ends the beat and the next one starts
    on its time over a new connection. A hive that serves no lane beats nothing, since the reconciler reads a presence
    record as a hive with spokes."""
    if not lanes(environ.get(EXCLUDED_ENV)):
        return
    beats = _Beats()
    while serving():
        try:
            _keep_beating(environ, serving, wait, beats)
        except TimeoutError as exc:
            reason = f"{type(exc).__name__}: {str(exc) or 'the store did not answer the connection'}"
            print(f"hive presence beat ended ({reason}); the next beat opens a new connection", file=sys.stderr)
            wait(beats.rest())
        except Exception as exc:
            print(f"hive presence beats stopped ({type(exc).__name__}: {exc}); starting again", file=sys.stderr)
            wait(IDLE_S)


def _keep_beating(
    environ: Mapping[str, str], serving: Callable[[], bool], wait: Callable[[float], object], beats: _Beats
) -> None:
    from scripts.events import factory
    from scripts.events.config import BusConfig
    from scripts.swarm import commands
    from scripts.swarm.store import SwarmError, connect, store_errors

    config = replace(BusConfig.from_environ(environ), provision=False)
    beats.started = time.monotonic()
    with beats.limit():
        bus = factory.open_bus(config)
    try:
        while serving():
            with beats.limit():
                try:
                    beats.slugs = readiness.Source(scoped(connect(), config.credentials)).slugs()
                except (SwarmError, *store_errors()) as exc:
                    print(f"hive presence kept its last swarms; the store read failed ({exc})", file=sys.stderr)
                _beat_each(bus, commands.hive_id(), beats.slugs)
            wait(beats.rest())
            beats.started = time.monotonic()
    finally:
        with suppress(TimeoutError), calls_within(presence.CLOSE_LIMIT_S):
            bus.close()


def _beat_each(bus: Any, hive: str, slugs: list[str]) -> None:
    """Beats the hive once in every swarm, those after a silent one too while the beat's limit lasts, then raises for the
    silent ones."""
    silent: dict[str, TimeoutError] = {}
    for slug in slugs:
        try:
            presence.beat(bus.for_swarm(slug), hive, presence.now_ms())
        except TimeoutError as exc:
            silent[slug] = exc
    if silent:
        raise TimeoutError(f"no answer for swarm {', '.join(silent)}") from next(iter(silent.values()))


def serve(environ: Mapping[str, str] = os.environ) -> threading.Thread | None:
    if (environ.get(BACKEND_ENV) or DEFAULT_BACKEND) == "memory":
        print(
            "hive lane spokes refused: the memory bus never sees the hub's ready offers; "
            f"a hive needs {BACKEND_ENV}=nats and {URL_ENV}",
            file=sys.stderr,
        )
        return None
    thread = threading.Thread(target=_serve, args=(environ,), name="lane-spokes", daemon=True)
    thread.start()
    beats = threading.Thread(target=_present, args=(environ, thread.is_alive), name="hive-presence", daemon=True)
    beats.start()
    starts.serve(environ)
    return thread
