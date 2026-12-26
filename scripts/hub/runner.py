import argparse
import functools
import hashlib
import os
import signal
import socket
import sys
import threading
import traceback
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any, NoReturn, cast

from scripts.ci_lab import lab_records, verdict_bus
from scripts.events.bus import Bus, Delivery, OpensSwarms, StateConflict, StateStore
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.factory import open_bus
from scripts.hive import auth, buckets
from scripts.hub import exits, lease, master_grants, registry, slots
from scripts.hub.admission import Admission
from scripts.hub.free_hub import FreeHub
from scripts.hub.registry import Reactor, Registry
from scripts.hub.split_loops import SplitLoops
from scripts.hub.thread_cost import ThreadCost
from scripts.scheduler.process_interval import Interval
from scripts.scheduler.process_timer import wait as scheduled_wait
from scripts.swarm import readiness, redis_grace, store
from scripts.swarm_ledger import ledger_link, storage
from scripts.swarm_ledger.repository import host_entries, postgres

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

VERSIONS = "hub-versions"
IDLE_S = 5.0
QUIET_S = 2.0
BATCH = 32
FETCH_TIMEOUT_MS = 500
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
    ) -> None:
        self._bus = bus
        self._reactors = list(reactors)
        apart = reactors.detached if detach else frozenset[str]()
        self._main = [reactor for reactor in self._reactors if reactor.name not in reactors.own_loop | apart]
        self._looped = [reactor for reactor in self._reactors if reactor.name in reactors.own_loop]
        self._detached = [reactor for reactor in self._reactors if reactor.name in apart]
        self._loops: dict[str, threading.Thread] = {}
        self._cost = ThreadCost()
        self._own_loop = threading.Event(), threading.Event()
        self._own_loop[1].set()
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
        self._start_detached(batch, timeout_ms)
        self._cost.report(self._loops)
        return {**self._lanes(batch, timeout_ms), **self._drain()}

    @property
    def at_work(self) -> bool:
        """Whether this hub holds the lease of any reactor."""
        with self._lock:
            return bool(self._holding)

    def _lanes(self, batch: int, timeout_ms: int) -> dict[str, list[str]]:
        if not self._looped:
            return self._round(self._main, batch, timeout_ms)
        ended, gone = self._own_loop = threading.Event(), threading.Event()
        served: dict[str, list[str]] = {}
        loop = threading.Thread(target=self._serve_own, args=(ended, gone, served, batch, timeout_ms), daemon=True)
        try:
            loop.start()
            passes = self._round(self._main, batch, timeout_ms)
            ended.set()
            loop.join()
        finally:
            ended.set()
        return {**passes, **served}

    def _serve_own(
        self,
        ended: threading.Event,
        gone: threading.Event,
        served: dict[str, list[str]],
        batch: int,
        timeout_ms: int,
    ) -> None:
        """Serve the own loop reactors for one pass and say when the loop is gone, which an interrupted join cannot
        tell. A loop that outlived the stop gives its leases back itself."""
        try:
            self._serve(ended, served, batch, timeout_ms)
        finally:
            gone.set()
            if self.stopped.is_set():
                for reactor in self._looped:
                    self._give_back(reactor.name)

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
            self._give_back(name)

    def _drain(self) -> dict[str, list[str]]:
        with self._served_lock:
            drained, self._detached_served = self._detached_served, {}
        return drained

    def _serve(self, ended: threading.Event, served: dict[str, list[str]], batch: int, timeout_ms: int) -> None:
        """Serve the own loop reactors round after round until the main lane has ended.

        A round of only standby or failed passes rests the idle wait first, and a reactor that stays on standby is
        reported once.
        """
        while True:
            passes = self._round(self._looped, batch, timeout_ms)
            for name, outcomes in passes.items():
                if name not in served or outcomes != ["standby"]:
                    served.setdefault(name, []).extend(outcomes)
            if _rested(ended, passes):
                return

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
                    self._split.took(name, self._leases[name].handed)
                else:
                    self._holding.discard(name)
            return held

    def stop(self) -> None:
        """Stop the hub and release its singleton leases. Each detached loop gives its own back as it ends; one still
        running after a bounded join keeps its lease, which expires on its own instead of letting another replica run
        beside it. The own loop reactors share one thread, so all their leases stay while one of them is at work."""
        ended, gone = self._own_loop
        with self._lock:
            self.stopped.set()
            self._holding.clear()
        ended.set()
        deadline = monotonic() + IDLE_S
        for loop in self._loops.values():
            loop.join(max(0.0, deadline - monotonic()))
        kept = set(self._loops)
        if not gone.wait(max(0.0, deadline - monotonic())):
            kept |= {reactor.name for reactor in self._looped}
        for name in self._leases:
            if name not in kept:
                self._give_back(name)

    def _give_back(self, name: str) -> None:
        if name not in self._leases:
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
        if not self._split.due(name):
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

    def _pass(self, reactor: Reactor, batch: int, timeout_ms: int) -> list[str]:
        singleton = reactor.name in self._leases
        guard = functools.partial(self._hold, reactor.name) if singleton else lambda: True
        if singleton and (self._split.awaits(reactor.name) or self._gives(reactor.name)):
            return ["standby"]
        if not guard():
            return ["standby"]
        outcomes = []
        for delivery in self._consumers[reactor.name].fetch(batch, timeout_ms):
            if singleton and outcomes and not guard():
                delivery.nak()
                outcomes.append("standby")
                continue
            outcomes.append(self._deliver(reactor, delivery))
        if reactor.poll is not None:
            try:
                reactor.poll(guard)
            except Exception:
                print(f"hub: reactor {reactor.name} timer callback failed", file=sys.stderr)
                traceback.print_exc()
                outcomes.append("failed")
        return outcomes

    def _deliver(self, reactor: Reactor, delivery: Delivery) -> str:
        event = delivery.event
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


def _rested(ended: threading.Event, passes: dict[str, list[str]], quiet: float = 0.0) -> bool:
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
    try:
        free.settle(hub.at_work)
    except Exception:
        print("hub: the free hub is not known", file=sys.stderr)
        traceback.print_exc()
    try:
        hub.look(free.known)
    except Exception:
        print("hub: the leases of the other hub are not read", file=sys.stderr)
        traceback.print_exc()


def _interrupted(*_: object) -> NoReturn:
    sys.exit(0)


def report_ready(bus: Bus, serving: str | None) -> None:
    """Open the bus of every swarm, so the first read waits for none, then create the serving file. A swarm that stays
    closed is named and never keeps the hub from turning ready."""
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
    if serving:
        Path(serving).touch()


def main(argv: list[str]) -> int:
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
    issued = _issued_credential(holder)
    if issued:
        os.environ[CREDENTIAL_ENV] = issued[1]
        _renewal(*issued)
    config = BusConfig.from_environ(os.environ)
    bus = open_bus(replace(config, reconnect=True) if config.backend == "nats" else config)
    buckets.provision(bus)
    source = None if config.backend == "memory" else readiness.Source()
    admission = Admission(source=source)
    admission.seats = functools.partial(bus.state, "account-slots")
    copier = counter = None
    if source is not None:
        admission.copy()
        copier = None if args.once else Interval(admission.copy, every=COPY_S)
        counter = None if args.once else Interval(admission.count_waiting, every=WAITING_S, at_once=True)
    free = None if args.once or config.backend == "memory" else FreeHub(bus, holder, LEASE_TTL_MS)
    slots.serve(bus, admitter=admission, free=free)
    exits.serve(bus)
    master_grants.serve(bus)
    report_ready(bus, serving)
    verdict_bus.provision(bus)
    if config.backend == "nats":
        lab_records.provision(bus, config.replicas)
    hub = HubRunner(bus, registry.configured(bus, source=source), holder, detach=not args.once)
    keeper = None if args.once else Interval(functools.partial(_renew_leases, hub), every=LEASE_RENEW_S)
    settler = free and Interval(functools.partial(_settle_claims, hub, free), every=LEASE_RENEW_S)
    for beside in filter(None, (keeper, settler, copier, counter)):
        beside.start()
    previous = signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    interrupted = signal.signal(signal.SIGINT, _interrupted)
    try:
        with host_entries.saved_every(SAVED_CHANGES):
            return {"run": _run}[args.action](hub, args.once)
    finally:
        hub.stop()
        if keeper is not None:
            keeper.close()
        bus.close()
        signal.signal(signal.SIGTERM, previous)
        signal.signal(signal.SIGINT, interrupted)
        for reader in filter(None, (copier, counter, settler)):
            with suppress(RuntimeError):
                reader.close()
