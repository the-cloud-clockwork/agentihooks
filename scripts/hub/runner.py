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
from time import sleep
from typing import TYPE_CHECKING, Any, NoReturn, cast

from scripts.ci_lab import lab_records, verdict_bus
from scripts.events.bus import Bus, Delivery, StateConflict, StateStore
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.factory import open_bus
from scripts.hive import auth, buckets
from scripts.hub import exits, lease, master_grants, registry, slots
from scripts.hub.admission import Admission
from scripts.hub.registry import Reactor, Registry
from scripts.scheduler.process_interval import Interval
from scripts.scheduler.process_timer import wait as scheduled_wait
from scripts.swarm import readiness, redis_grace, store
from scripts.swarm_ledger import ledger_link, storage
from scripts.swarm_ledger.repository import postgres

if TYPE_CHECKING:
    from redis import Redis

VERSIONS = "hub-versions"
IDLE_S = 5.0
BATCH = 32
FETCH_TIMEOUT_MS = 500
LEASE_TTL_MS = 15_000
LEASE_RENEW_S = LEASE_TTL_MS / 1000 / 3
CREDENTIAL_ENV = "AGENTIHOOKS_CONTROLLER_CREDENTIAL"
SERVING_ENV = "AGENTIHOOKS_HUB_SERVING_FILE"
KEEP_S = auth.SERVICE_TTL_S / 3
COPY_S = 30.0
WAITING_S = 40.0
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
        self._detacher: threading.Thread | None = None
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
        self._turns = {name: threading.Lock() for name in self._leases}
        self._holding: set[str] = set()
        self._lock = threading.Lock()
        self.stopped = threading.Event()

    def run_once(self, batch: int = BATCH, timeout_ms: int = FETCH_TIMEOUT_MS) -> dict[str, list[str]]:
        self._start_detached(batch, timeout_ms)
        return {**self._lanes(batch, timeout_ms), **self._drain()}

    def _lanes(self, batch: int, timeout_ms: int) -> dict[str, list[str]]:
        if not self._looped:
            return self._round(self._main, batch, timeout_ms)
        ended = threading.Event()
        served: dict[str, list[str]] = {}
        loop = threading.Thread(target=self._serve, args=(ended, served, batch, timeout_ms))
        loop.start()
        try:
            passes = self._round(self._main, batch, timeout_ms)
        finally:
            ended.set()
            loop.join()
        return {**passes, **served}

    def _start_detached(self, batch: int, timeout_ms: int) -> None:
        if not self._detached or self._detacher is not None:
            return
        self._detacher = threading.Thread(
            target=self._serve_detached, args=(batch, timeout_ms), name=DETACHED_THREAD, daemon=True
        )
        self._detacher.start()

    def _serve_detached(self, batch: int, timeout_ms: int) -> None:
        """Serve the detached reactors round after round until the hub stops, keeping their outcomes for the next pass.

        A pass never joins this loop, so a slow poll here cannot hold the main lane; it rests like the own loop. The
        ledger client refuses a credential with SystemExit, which would end this thread without a line and keep the
        reactors after the refused one from their turn; no signal handler raises it here, because those run in the main
        thread.
        """
        while True:
            passes: dict[str, list[str]] = {}
            for reactor in self._detached:
                try:
                    passes |= self._round([reactor], batch, timeout_ms)
                except SystemExit:
                    print(f"hub: reactor {reactor.name} was refused", file=sys.stderr)
                    traceback.print_exc()
                    passes[reactor.name] = ["failed"]
            with self._served_lock:
                for name, outcomes in passes.items():
                    if name not in self._detached_served or outcomes != ["standby"]:
                        self._detached_served.setdefault(name, []).extend(outcomes)
            if _rested(self.stopped, passes):
                return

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
        """Renew the held leases, passing over one a loop is acquiring: that acquire renews it, and a wait for a
        stalled one would let the other leases expire."""
        with self._lock:
            held = sorted(self._holding)
        for name in held:
            if self._turns[name].acquire(blocking=False):
                try:
                    self._acquire(name)
                finally:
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
                else:
                    self._holding.discard(name)
            return held

    def stop(self) -> None:
        """Stop the hub and release its singleton leases, keeping those of a detached loop still running after a
        bounded join so its lease expires on its own instead of letting another replica run beside it."""
        with self._lock:
            self.stopped.set()
            self._holding.clear()
        lingering: set[str] = set()
        if self._detacher is not None:
            self._detacher.join(IDLE_S)
            if self._detacher.is_alive():
                lingering = {reactor.name for reactor in self._detached}
        for name, held in [(name, held) for name, held in self._leases.items() if name not in lingering]:
            try:
                with self._turns[name]:
                    held.release()
            except Exception:
                print(f"hub: reactor {name} lease release failed", file=sys.stderr)
                traceback.print_exc()

    def _pass(self, reactor: Reactor, batch: int, timeout_ms: int) -> list[str]:
        singleton = reactor.name in self._leases
        guard = functools.partial(self._hold, reactor.name) if singleton else lambda: True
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


def _rested(ended: threading.Event, passes: dict[str, list[str]]) -> bool:
    return ended.wait(IDLE_S * _resting(passes))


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


def _issued_credential(holder: str) -> tuple["Redis", str] | None:
    if not ledger_link.remote():
        return None
    redis = store.redis_client()
    return redis, auth.issue_service(redis, f"hub-{holder}")


def _renew_forever(redis: "Redis", credential: str) -> None:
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


def _renewal(redis: "Redis", credential: str) -> threading.Thread:
    thread = threading.Thread(target=_renew_forever, args=(redis, credential), daemon=True)
    thread.start()
    return thread


def _renew_leases(hub: HubRunner) -> None:
    try:
        hub.renew()
    except Exception:
        print("hub: reactor lease renewal failed", file=sys.stderr)
        traceback.print_exc()


def _interrupted(*_: object) -> NoReturn:
    sys.exit(0)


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
        counter = None if args.once else Interval(admission.count_waiting, every=WAITING_S)
    slots.serve(bus, admitter=admission)
    exits.serve(bus)
    master_grants.serve(bus)
    if serving:
        Path(serving).touch()
    verdict_bus.provision(bus)
    if config.backend == "nats":
        lab_records.provision(bus, config.replicas)
    hub = HubRunner(bus, registry.configured(bus, source=source), holder, detach=not args.once)
    keeper = None if args.once else Interval(functools.partial(_renew_leases, hub), every=LEASE_RENEW_S)
    if keeper is not None:
        keeper.start()
    if copier is not None:
        copier.start()
    if counter is not None:
        counter.start()
    previous = signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    interrupted = signal.signal(signal.SIGINT, _interrupted)
    try:
        return {"run": _run}[args.action](hub, args.once)
    finally:
        hub.stop()
        if keeper is not None:
            keeper.close()
        bus.close()
        signal.signal(signal.SIGTERM, previous)
        signal.signal(signal.SIGINT, interrupted)
        for reader in filter(None, (copier, counter)):
            with suppress(RuntimeError):
                reader.close()
