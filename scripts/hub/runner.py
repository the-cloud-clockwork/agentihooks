import argparse
import functools
import hashlib
import os
import signal
import socket
import sys
import threading
import traceback
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from contextvars import copy_context
from dataclasses import replace
from pathlib import Path
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any, NoReturn, cast

from hooks.prompt_budget import process_start
from scripts.ci_lab import lab_records, verdict_bus
from scripts.events.bus import Bus, Delivery, OpensSwarms, StateConflict, StateStore
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.factory import open_bus
from scripts.events.nats import NatsBus
from scripts.events.nats_legacy import EVENTS_MAX_AGE_S
from scripts.hive import auth, buckets
from scripts.hive.account_slots import REQUEST_TIMEOUT_MS
from scripts.hub import exits, lease, master_grants, readers, registry, slots
from scripts.hub.admission import Admission
from scripts.hub.claims_first import CLAIMS
from scripts.hub.free_hub import FreeHub
from scripts.hub.registry import Reactor, Registry
from scripts.hub.split_loops import SplitLoops
from scripts.hub.thread_cost import ThreadCost
from scripts.scheduler.process_interval import Interval
from scripts.scheduler.process_timer import wait as scheduled_wait
from scripts.swarm import gate_wait, readiness, redis_grace, store
from scripts.swarm_ledger import ledger_link, storage
from scripts.swarm_ledger.repository import host_entries, postgres

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

VERSIONS = "hub-versions"
IDLE_S = 5.0
QUIET_S = 2.0
BATCH = 32
FETCH_TIMEOUT_MS = 500
ANSWER_S = REQUEST_TIMEOUT_MS / 1000
LEASE_TTL_MS = 15_000
LEASE_RENEW_S = LEASE_TTL_MS / 1000 / 3
CREDENTIAL_ENV = "AGENTIHOOKS_CONTROLLER_CREDENTIAL"
SERVING_ENV = "AGENTIHOOKS_HUB_SERVING_FILE"
KEEP_S = auth.SERVICE_TTL_S / 3
COPY_S = 30.0
WAITING_S = 40.0
OPEN_S = 20.0
SAVED_CHANGES = 200
SWITCH_INTERVAL_S = 0.0005
CAN_WAIT = frozenset({"record-sweep", "preemption"})
ALONE_MS = 120_000
DETACHED_THREAD = "hub-detached"


def handled_key(reactor: Reactor, event: Envelope) -> str:
    digest = hashlib.sha256(f"{event.swarm}\0{event.key}".encode()).hexdigest()
    return f"{reactor.name}.{event.entity}.{digest}"


def retry_delay(retry_ms: tuple[int, ...], attempt: int) -> int:
    return retry_ms[min(attempt, len(retry_ms)) - 1] if retry_ms else 0


def record(store: StateStore, key: str, version: int) -> None:
    entry = store.get(key)
    if entry is not None and int(entry.value) >= version:
        return
    try:
        if entry is None:
            store.create(key, str(version).encode())
        else:
            store.update(key, str(version).encode(), entry.revision)
    except StateConflict:
        record(store, key, version)


# A hung handler keeps its singleton lease until the process stops, because a thread renews held leases.
class HubRunner:
    def __init__(
        self,
        bus: Bus,
        reactors: Registry,
        holder: str,
        clock: lease.Clock = lease.wall_ms,
        lease_ttl_ms: int = LEASE_TTL_MS,
        detach: bool = True,
        free: Callable[[], bool] | None = None,
    ) -> None:
        """FREE tells whether another hub is free of loops and answers the claims; without it no poll is held back."""
        self._bus = bus
        self._marks_checked = False
        self._free, self._clock = free, clock
        self._taken_ms: dict[str, int] = {}
        self._reactors = list(reactors)
        apart = reactors.detached if detach else frozenset[str]()
        self._main = [reactor for reactor in self._reactors if reactor.name not in apart]
        self._detached = [reactor for reactor in self._reactors if reactor.name in apart]
        self._loops: dict[str, threading.Thread] = {}
        self._polls: dict[str, threading.Thread] = {}
        self._poll_threads: set[threading.Thread] = set()
        self._cost = ThreadCost()
        self._detached_served: dict[str, list[str]] = {}
        self._served_lock = threading.Lock()
        self._versions = bus.state(VERSIONS)
        self._consumers = {
            r.name: bus.events.consumer(registry.durable(r), r.subject, r.policy) for r in self._reactors
        }
        leases = bus.state(lease.BUCKET)
        self._leases = {
            r.name: lease.Lease(leases, f"reactor.{r.name}", holder, lease_ttl_ms, clock)
            for r in self._reactors
            if r.singleton
        }
        self._split = SplitLoops(leases, self._leases, holder, lease_ttl_ms, clock)
        self._turns = {name: threading.Lock() for name in self._leases}
        self._holding: set[str] = set()
        self._lock = threading.Lock()
        self.stopped = threading.Event()

    def run_once(self, batch: int = BATCH, timeout_ms: int = FETCH_TIMEOUT_MS) -> dict[str, list[str]]:
        if not self._marks_checked:
            self._marks_checked = True
            reconcile = getattr(self._bus, "reconcile_marks_age", None)
            if callable(reconcile):
                try:
                    reconcile()
                    status = cast(Callable[[], dict[str, float | int | str]], getattr(self._bus, "marks_age_status"))()
                    print(
                        f"hub: handled marks age_s={status['age_s']} messages={status['messages']} oldest={status['oldest']}",
                        file=sys.stderr,
                    )
                except Exception as error:
                    print(f"hub: handled marks audit failed: {type(error).__name__}: {error}", file=sys.stderr)
        self._start_detached(batch, timeout_ms)
        self._cost.report(self._loops)
        return {**self._round(self._main, batch, timeout_ms), **self._drain()}

    @property
    def at_work(self) -> bool:
        """Whether this hub holds the lease of any reactor."""
        with self._lock:
            return bool(self._holding)

    def _start_detached(self, batch: int, timeout_ms: int) -> None:
        for reactor in self._detached:
            if reactor.name in self._loops:
                continue
            loop = threading.Thread(
                target=self._serve_detached, args=(reactor, batch, timeout_ms), name=DETACHED_THREAD, daemon=True
            )
            loop.start()
            self._loops[reactor.name] = loop

    def _serve_detached(self, reactor: Reactor, batch: int, timeout_ms: int) -> None:
        """Serve one detached reactor round after round until the hub stops, keeping its outcomes for the next pass.

        A pass never joins this loop, so neither a pass nor another reactor's work holds back its lease. The ledger
        client refuses a credential with SystemExit, which would end this thread, so anything raised is a failed round;
        no signal handler raises here, because those run in the main thread. A round that handled nothing rests as long
        as it took and at least QUIET_S, so the loops together do not flood the bus. The loop gives its lease back when
        it ends, which for a reactor still at work can be after the hub stopped.
        """
        name = reactor.name
        try:
            while True:
                began = monotonic()
                try:
                    passes = self._round([reactor], batch, timeout_ms)
                except BaseException:
                    print(f"hub: reactor {name} failed outside its handler", file=sys.stderr)
                    traceback.print_exc()
                    passes = {name: ["failed"]}
                outcomes = passes[name]
                with self._served_lock:
                    if outcomes and (name not in self._detached_served or outcomes != ["standby"]):
                        self._detached_served.setdefault(name, []).extend(outcomes)
                if _rested(self.stopped, passes, 0.0 if outcomes else max(QUIET_S, monotonic() - began)):
                    return
        finally:
            if not self.stopped.is_set():
                print(f"hub: the loop of reactor {name} ended", file=sys.stderr)
            poll = self._polls.get(name)
            if poll is not None and poll.ident is not None:
                poll.join()
            self._give_back(name)

    def _drain(self) -> dict[str, list[str]]:
        with self._served_lock:
            drained, self._detached_served = self._detached_served, {}
        return drained

    def _round(self, reactors: list[Reactor], batch: int, timeout_ms: int) -> dict[str, list[str]]:
        passes = {}
        for reactor in reactors:
            try:
                passes[reactor.name] = self._pass(reactor, batch, timeout_ms)
            except Exception:
                print(f"hub: reactor {reactor.name} transport failed", file=sys.stderr)
                traceback.print_exc()
                passes[reactor.name] = ["failed"]
        return passes

    def renew(self) -> None:
        """Renew the held leases side by side, so a pass lasts as long as its slowest lease and not as long as all of
        them in one line, and wait for them at most LEASE_RENEW_S, so a stalled one never holds back the next pass."""
        with self._lock:
            held = sorted(self._holding)
        renewals = [threading.Thread(target=self._renew, args=(name,), daemon=True) for name in held]
        for renewal in renewals:
            renewal.start()
        deadline = monotonic() + LEASE_RENEW_S
        for renewal in renewals:
            renewal.join(max(0.0, deadline - monotonic()))

    def _renew(self, name: str) -> None:
        """Renew one held lease, passing over one a loop or an earlier renewal is acquiring: that acquire renews it.
        One given back since the names were read stays free. A failure and a slow renewal name their lease."""
        if self._turns[name].acquire(blocking=False):
            began = monotonic()
            try:
                if name in self._holding:
                    self._acquire(name)
            except Exception:
                print(f"hub: the renewal of lease {name} failed", file=sys.stderr)
                traceback.print_exc()
            finally:
                if (took := monotonic() - began) > LEASE_RENEW_S:
                    print(f"hub: the renewal of lease {name} took {took:.1f} seconds", file=sys.stderr)
                self._turns[name].release()

    def _hold(self, name: str) -> bool:
        """The lease check of a loop, made before each of its steps; it waits for a claim this hub answers itself."""
        if not self.stopped.is_set():
            CLAIMS.give_way()
        with self._turns[name]:
            return self._acquire(name)

    def _acquire(self, name: str) -> bool:
        """Acquire the lease whose turn the caller holds; the shared lock covers only the record of it, so a stalled
        bus call holds back no other lease."""
        if self.stopped.is_set():
            return False
        held = self._leases[name].acquire()
        with self._lock:
            if self.stopped.is_set():
                return False
            if held != (name in self._holding):
                print(f"{name}: lease {'taken' if held else 'lost'} by {self._leases[name].holder}")
                if held:
                    self._holding.add(name)
                    if name in CAN_WAIT:
                        self._taken_ms[name] = self._clock()
                    self._split.took(name, self._leases[name].handed)
                else:
                    self._holding.discard(name)
            return held

    def stop(self) -> None:
        """Stop the hub and release its singleton leases. Each detached loop gives its own back as it ends; one still
        running after a bounded join keeps its lease, which expires on its own instead of letting another replica run
        beside it."""
        with self._lock:
            self.stopped.set()
            self._holding.clear()
        deadline = monotonic() + IDLE_S
        current = threading.current_thread()
        for loop in self._loops.values():
            if loop is not current:
                loop.join(max(0.0, deadline - monotonic()))
        with self._lock:
            polls = list(self._poll_threads)
        for poll in polls:
            if poll.ident is not None and poll is not current:
                poll.join(max(0.0, deadline - monotonic()))
        for name in self._leases:
            if name not in self._loops:
                self._give_back(name)

    def _give_back(self, name: str) -> None:
        if name not in self._leases:
            return
        if self._polling(name):
            return
        try:
            with self._turns[name]:
                with self._lock:
                    self._holding.discard(name)
                self._leases[name].release()
        except Exception:
            print(f"hub: reactor {name} lease release failed", file=sys.stderr)
            traceback.print_exc()

    def look(self, free: bool) -> None:
        """Look whether the loops are split between this hub and another; FREE tells whether another hub is free."""
        with self._lock:
            own = frozenset(self._holding)
        self._split.look(own, free)

    def _gives(self, name: str) -> bool:
        """Give the lease to the hub with the other loops when a split is ready to end. Only the loop of that reactor
        asks, before its round, so no handler is at work; the turn keeps a renewal from taking it back."""
        if self._polling(name) or not self._split.due(name):
            return False
        try:
            with self._turns[name]:
                home = self._split.home(name)
                if not home:
                    return False
                if not self._leases[name].release():
                    print(f"hub: the lease of reactor {name} is not given", file=sys.stderr)
                    return False
                with self._lock:
                    self._holding.discard(name)
        except Exception:
            print(f"hub: the lease of reactor {name} is not given", file=sys.stderr)
            traceback.print_exc()
            return False
        self._split.gave(name, home)
        return True

    def _polling(self, name: str) -> bool:
        with self._lock:
            return name in self._polls

    def _start_poll(self, reactor: Reactor, guard: Callable[[], bool]) -> None:
        poll = threading.Thread(
            target=self._serve_poll,
            args=(reactor, guard),
            name=f"hub-poll-{reactor.name}",
            daemon=True,
        )
        with self._lock:
            if reactor.name in self._polls:
                return
            self._polls[reactor.name] = poll
            self._poll_threads = {thread for thread in self._poll_threads if thread.ident is None or thread.is_alive()}
            self._poll_threads.add(poll)
        try:
            poll.start()
        except Exception:
            with self._lock:
                self._polls.pop(reactor.name, None)
                self._poll_threads.discard(poll)
            raise

    def _serve_poll(self, reactor: Reactor, guard: Callable[[], bool]) -> None:
        try:
            if reactor.poll is not None and guard():
                reactor.poll(guard)
        except BaseException:
            print(f"hub: reactor {reactor.name} timer callback failed", file=sys.stderr)
            traceback.print_exc()
        finally:
            with self._lock:
                self._polls.pop(reactor.name, None)
            if self.stopped.is_set() and reactor.name not in self._loops:
                self._give_back(reactor.name)

    def _pass(self, reactor: Reactor, batch: int, timeout_ms: int) -> list[str]:
        singleton = reactor.name in self._leases
        guard = functools.partial(self._hold, reactor.name) if singleton else lambda: True
        if singleton and (self._split.awaits(reactor.name) or self._gives(reactor.name)):
            return ["standby"]
        if not guard():
            return ["standby"]
        outcomes: list[str] = []
        deliveries = self._consumers[reactor.name].fetch(batch, timeout_ms)
        if reactor.side_by_side > 1 and len(deliveries) > 1:
            outcomes = self._serve_side_by_side(reactor, deliveries, guard)
        else:
            for delivery in deliveries:
                outcomes.append(self._deliver_held(reactor, delivery, guard if outcomes else lambda: True))
        if reactor.poll is not None and not self._waits(reactor.name):
            try:
                if reactor.background_poll:
                    self._start_poll(reactor, guard)
                else:
                    reactor.poll(guard)
            except Exception:
                print(f"hub: reactor {reactor.name} timer callback failed", file=sys.stderr)
                traceback.print_exc()
                outcomes.append("failed")
        return outcomes

    def _deliver_held(self, reactor: Reactor, delivery: Delivery, guard: Callable[[], bool]) -> str:
        if not guard():
            delivery.nak()
            return "standby"
        return self._deliver(reactor, delivery)

    def _serve_side_by_side(self, reactor: Reactor, deliveries: list[Delivery], guard: Callable[[], bool]) -> list[str]:
        """Handle a batch on several threads, the events of one entity in their order on one of them. The threads are
        daemons, so a hub told to stop never waits for a handler still at work. The ledger client refuses a credential
        with SystemExit, which would end a thread without a word, so anything raised is a failed event."""
        entities: dict[str, list[Delivery]] = {}
        for delivery in deliveries:
            entities.setdefault(handled_key(reactor, delivery.event), []).append(delivery)
        waiting, outcomes = deque(entities.values()), list[str]()

        def serve() -> None:
            while True:
                try:
                    entity = waiting.popleft()
                except IndexError:
                    return
                for delivery in entity:
                    try:
                        outcomes.append(self._deliver_held(reactor, delivery, guard))
                    except BaseException:
                        print(f"hub: reactor {reactor.name} transport failed", file=sys.stderr)
                        traceback.print_exc()
                        outcomes.append("failed")

        threads = [
            threading.Thread(target=copy_context().run, args=(serve,), name=f"hub-serve-{reactor.name}", daemon=True)
            for _ in range(min(reactor.side_by_side, len(entities)))
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return outcomes

    def _waits(self, name: str) -> bool:
        """Whether the poll of NAME is held back: this hub answers the claims itself, and it took the loop less than
        ALONE_MS ago, as the one fresh hub of a roll does until the next one is ready."""
        if name not in CAN_WAIT or self._free is None or self._free():
            return False
        return 0 <= self._clock() - self._taken_ms.get(name, 0) < ALONE_MS

    def _deliver(self, reactor: Reactor, delivery: Delivery) -> str:
        event = delivery.event
        age = EVENTS_MAX_AGE_S if callable(getattr(self._bus, "reconcile_marks_age", None)) else None
        if age is not None and self._clock() - event.time > age * 1000:
            delivery.ack()
            return "skipped"
        key = handled_key(reactor, event)
        entry = self._versions.get(key)
        if entry is not None and int(entry.value) >= event.version:
            delivery.ack()
            return "skipped"
        try:
            view = self._bus.for_swarm(event.swarm)
            if view is not self._bus:
                buckets.provision(view)
            reactor.handler(event)
        except Exception:
            print(f"hub: reactor {reactor.name} failed on event {event.id}", file=sys.stderr)
            traceback.print_exc()
            delivery.nak(retry_delay(reactor.retry_ms, delivery.attempt))
            return "failed"
        record(self._versions, key, event.version)
        delivery.ack()
        return "handled"


def _resting(passes: dict[str, list[str]]) -> bool:
    return all(outcomes == ["standby"] for outcomes in passes.values()) or any(
        "failed" in outcomes for outcomes in passes.values()
    )


def _rested(ended: threading.Event, passes: dict[str, list[str]], quiet: float) -> bool:
    return ended.wait(IDLE_S if _resting(passes) else quiet)


def _idle(outage: redis_grace.Outage) -> None:
    try:
        scheduled_wait(IDLE_S)
    except store.store_errors() as exc:
        if not outage.tolerated():
            raise
        print(
            f"hub: Redis refused the idle wait inside the Redis grace window, waiting on the local clock: {exc}",
            file=sys.stderr,
        )
        sleep(IDLE_S)
    else:
        outage.ended()


def _run(hub: HubRunner, once: bool) -> int:
    outage = redis_grace.Outage.from_environ()
    while True:
        passes = hub.run_once()
        for name, outcomes in passes.items():
            for outcome in outcomes:
                print(f"{name}: {outcome}")
        if once:
            return 0
        if _resting(passes):
            _idle(outage)
        else:
            outage.ended()


def _issued_credential(holder: str) -> tuple["StoreClient", str] | None:
    if not ledger_link.remote():
        return None
    redis = store.redis_client()
    return redis, auth.issue_service(redis, f"hub-{holder}")


def _renew_forever(redis: "StoreClient", credential: str) -> None:
    while True:
        try:
            scheduled_wait(KEEP_S)
        except Exception:
            print("hub: service credential renewal wait failed", file=sys.stderr)
            traceback.print_exc()
            sleep(KEEP_S)
        try:
            auth.keep_service(redis, credential)
        except Exception:
            print("hub: service credential renewal failed", file=sys.stderr)
            traceback.print_exc()


def _renewal(redis: "StoreClient", credential: str) -> threading.Thread:
    thread = threading.Thread(target=_renew_forever, args=(redis, credential), daemon=True)
    thread.start()
    return thread


def _renew_leases(hub: HubRunner) -> None:
    try:
        hub.renew()
    except Exception:
        print("hub: reactor lease renewal failed", file=sys.stderr)
        traceback.print_exc()


def _settle_claims(hub: HubRunner, free: FreeHub) -> None:
    """A hub that is stopping reads as free of loops, so it settles nothing: at_work is read before the stopped mark,
    which stop sets together with clearing the held loops."""
    at_work = hub.at_work
    if hub.stopped.is_set():
        return
    try:
        free.settle(at_work)
    except Exception:
        print("hub: the free hub is not known", file=sys.stderr)
        traceback.print_exc()
    try:
        hub.look(free.known)
    except Exception:
        print("hub: the leases of the other hub are not read", file=sys.stderr)
        traceback.print_exc()


def _leave_claims(settler: Interval | None, free: FreeHub | None) -> None:
    """End the settler with its join, so no tick takes the lease again, then give the lease claims back."""
    if settler is None or free is None:
        return
    for step in (settler.close, free.leave):
        try:
            step()
        except Exception:
            print("hub: the lease claims is not given back", file=sys.stderr)
            traceback.print_exc()


def _stop_serving(bus: Bus) -> None:
    """Take no new request, so the other hub answers it; a failure never keeps the hub from its stop."""
    if isinstance(bus, NatsBus):
        try:
            bus.stop_serving()
        except Exception:
            print("hub: its requests are not handed to the other hub", file=sys.stderr)
            traceback.print_exc()


def _finish_serving(bus: Bus) -> None:
    """Wait at most ANSWER_S for the answers to the requests this hub took, as long as their hives wait for them."""
    if isinstance(bus, NatsBus):
        try:
            left = bus.finish_serving(ANSWER_S)
        except Exception:
            print("hub: the requests it took are not answered", file=sys.stderr)
            traceback.print_exc()
            return
        if left:
            print(f"hub: {left} asks it took are not answered", file=sys.stderr)


def _interrupted(*_: object) -> NoReturn:
    sys.exit(0)


def report_ready(bus: Bus, serving: str | None) -> None:
    """Open the bus of every swarm, so the first read waits for none, then create the serving file. A swarm that stays
    closed is named and never keeps the hub from turning ready."""
    if isinstance(bus, NatsBus):
        bus.reconcile_event_age()
    if isinstance(bus, OpensSwarms):
        began = monotonic()
        try:
            closed = bus.open_swarms(OPEN_S)
        except Exception:
            print("hub: the swarms are not opened before the first read", file=sys.stderr)
            traceback.print_exc()
        else:
            for swarm, reason in closed.items():
                print(f"hub: the bus of swarm {swarm!r} is not open yet: {reason}", file=sys.stderr)
            took = f"{monotonic() - began:.1f} seconds"
            said = (
                f"swarms not open after {took}: {len(closed)}" if closed else f"opened the bus of every swarm in {took}"
            )
            print(f"hub: {said}", file=sys.stderr)
    if isinstance(bus, NatsBus):
        try:
            counts = bus.reader_position_counts()
        except Exception as error:
            print(f"hub: reader position audit failed: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        else:
            print(
                f"hub: reader positions lasting={counts['lasting']} legacy={counts['legacy']} "
                f"differing={counts['differing']}",
                file=sys.stderr,
                flush=True,
            )
    if serving:
        Path(serving).touch()


class _Start:
    """The seconds each step of a hub's start took, from the moment its process began."""

    def __init__(self) -> None:
        self._began = self._last = process_start()
        self._steps: list[str] = []
        self.did("load")

    def did(self, step: str) -> None:
        now = monotonic()
        self._steps.append(f"{step}={now - self._last:.1f}")
        self._last = now

    def said(self) -> str:
        return f"hub: ready {self._last - self._began:.1f} seconds after its process began: {' '.join(self._steps)}"


def main(argv: list[str]) -> int:
    start = _Start()
    parser = argparse.ArgumentParser(prog="agentihooks hub")
    parser.add_argument("action", choices=("run",))
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    serving = os.environ.get(SERVING_ENV)
    if serving:
        Path(serving).unlink(missing_ok=True)
    if cast(Any, ledger_link).remote() and not storage.shared():
        print(
            f"hub: a hosted hub writes task claims in process over the shared database and needs {postgres.URL}",
            file=sys.stderr,
        )
        return 2
    sys.setswitchinterval(SWITCH_INTERVAL_S)
    holder = os.environ.get("HOSTNAME") or socket.gethostname()
    issued = gate_wait.reached(functools.partial(_issued_credential, holder), "hub")
    if issued:
        os.environ[CREDENTIAL_ENV] = issued[1]
        _renewal(*issued)
    start.did("login")
    config = BusConfig.from_environ(os.environ)
    bus = open_bus(replace(config, reconnect=True) if config.backend == "nats" else config)
    start.did("bus")
    buckets.provision(bus)
    start.did("buckets")
    source = None if config.backend == "memory" else readiness.Source()
    admission = Admission(source=source)
    admission.seats = functools.partial(bus.state, "account-slots")
    copier = counter = None
    if source is not None:
        admission.copy()
        copier = None if args.once else Interval(admission.copy, every=COPY_S)
        counter = None if args.once else Interval(admission.count_waiting, every=WAITING_S, at_once=True)
    start.did("copies")
    free = None if args.once or config.backend == "memory" else FreeHub(bus, holder, LEASE_TTL_MS)
    slots.serve(bus, admitter=admission, free=free)
    exits.serve(bus)
    master_grants.serve(bus)
    reactors = registry.configured(bus, source=source)
    if isinstance(bus, NatsBus):
        readers.configure(bus, reactors, lambda: admission.store)
    start.did("answers")
    report_ready(bus, serving)
    start.did("swarms")
    copy_line = "".join(
        f" copies_{name}={count}/{elapsed}ms" for name, (count, elapsed) in admission.copy_times.items()
    )
    print(f"{start.said()}{copy_line}", file=sys.stderr)
    verdict_bus.provision(bus)
    if config.backend == "nats":
        lab_records.provision(bus, config.replicas)
    known = None if free is None else lambda: free.known
    hub = HubRunner(bus, reactors, holder, detach=not args.once, free=known)
    keeper = None if args.once else Interval(functools.partial(_renew_leases, hub), every=LEASE_RENEW_S)
    settler = None if free is None else Interval(functools.partial(_settle_claims, hub, free), every=LEASE_RENEW_S)
    for beside in filter(None, (keeper, settler, copier, counter)):
        beside.start()
    previous = signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    interrupted = signal.signal(signal.SIGINT, _interrupted)
    try:
        with host_entries.saved_every(SAVED_CHANGES):
            return {"run": _run}[args.action](hub, args.once)
    finally:
        _stop_serving(bus)
        hub.stop()
        _leave_claims(settler, free)
        _finish_serving(bus)
        if keeper is not None:
            keeper.close()
        bus.close()
        signal.signal(signal.SIGTERM, previous)
        signal.signal(signal.SIGINT, interrupted)
        for reader in filter(None, (copier, counter)):
            with suppress(RuntimeError):
                reader.close()
