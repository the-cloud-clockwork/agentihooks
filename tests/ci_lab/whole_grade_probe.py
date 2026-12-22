"""Throwaway: one whole grade through the real scheduler and queue, nine workers that lease, beat and finish meanwhile.

python -m tests.ci_lab.whole_grade_probe redis|records URL FOLDER UNITS ; prints one JSON line."""

import json
import os
import statistics
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from scripts.ci_lab import lab_records, scheduler, verdict_bus
from scripts.ci_lab.leases import Grant, Leases
from scripts.ci_lab.objects import LocalObjects, upload_path
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.units import Unit
from scripts.events import nats
from scripts.events.bus import StateConflict
from scripts.events.config import BusConfig
from scripts.inbox.records import Records
from tests.ci_lab.scheduler_fixtures import Expander
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Inbox, Lab, Run, key, plan

WORKERS, SLOTS, TTL_MS, LONGEST_S = 9, 4, 120_000, 480
JOB_S = float(os.environ.get("PROBE_JOB_S", "1"))
PARTS = {
    "queue": ("tally", "jobs", "slots", "pending", "enqueue", "expired", "prune", "offers"),
    "store": ("put", "get"),
    "": ("_keep", "_uploaded", "_contributions", "_survey", "_post", "_advance", "_admit", "_intake", "_release"),
}
WITH, WITHOUT = "lease with a job", "lease without a job"


def now_ms() -> int:
    return int(time.time() * 1000)


def units(first: int, count: int) -> tuple[Unit, ...]:
    members = tuple(f"tests/a/test_{part}.py::test_{'x' * 60}" for part in range(12))
    return tuple(Unit("test", key("test", number), members) for number in range(first, first + count))


def opened(where: str, url: str) -> tuple[Any, dict[str, str]]:
    if where == "redis":
        return lab_records.opened({}, url), {}
    environ = {lab_records.SWITCH: "true", "AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": url}
    environ[verdict_bus.SWITCH] = "true"
    hub = nats.open_bus(BusConfig(backend="nats", url=url))
    lab_records.provision(hub, environ)
    verdict_bus.provision(hub)
    return lab_records.opened(environ, ""), environ


def time_parts(engine: scheduler.Scheduler, measured: "Measured") -> None:
    """Time what a pass calls, in the thread that runs the passes only."""
    for owner, names in PARTS.items():
        held = getattr(engine, owner) if owner else engine
        for name in names:
            setattr(held, name, measured.part(f"part {owner}.{name}", getattr(held, name)))


class Measured:
    def __init__(self) -> None:
        self.took: dict[str, list[float]] = {}
        self.failed: Counter[str] = Counter()
        self.lock = threading.Lock()

    def fail(self, what: str) -> None:
        with self.lock:
            self.failed[what[:160]] += 1

    def __call__(self, name: str, call: Callable[[], Any], other: str = "") -> Any:
        """The answer of call, whose time counts under name, or under other when the answer is empty."""
        began = time.monotonic()
        try:
            answer = call()
        except Exception as error:
            self.fail(f"{name} {type(error).__name__}: {error}")
            return None
        with self.lock:
            self.took.setdefault(name if answer or not other else other, []).append(time.monotonic() - began)
        return answer

    def part(self, name: str, call: Callable[..., Any]) -> Callable[..., Any]:
        def timed(*args: Any, **kwargs: Any) -> Any:
            if threading.current_thread() is not threading.main_thread():
                return call(*args, **kwargs)
            began = time.monotonic()
            try:
                return call(*args, **kwargs)
            finally:
                with self.lock:
                    self.took.setdefault(name, []).append(time.monotonic() - began)

        return timed

    def spread(self) -> dict[str, str]:
        rows: dict[str, str] = {}
        for name, values in sorted(self.took.items()):
            held = [value * 1000 for value in sorted(values)]
            late, middle = held[min(len(held) - 1, int(len(held) * 0.95))], statistics.median(held)
            rows[name] = (
                f"n {len(held)}, median {middle:.0f}, 95% {late:.0f}, max {held[-1]:.0f} ms, all {sum(held) / 1000:.1f} s"
            )
        return rows


class Worker:
    """One worker of SLOTS slots: it leases in one thread and beats and finishes its jobs in another."""

    def __init__(self, name: str, leases: Leases, objects: LocalObjects, measured: Measured, end: threading.Event):
        self.name, self.leases, self.objects, self.measured, self.end = name, leases, objects, measured, end
        self.running: list[tuple[float, Grant]] = []
        self.beaten: set[str] = set()
        self.ran: Counter[str] = Counter()

    def start(self) -> list[threading.Thread]:
        threads = [threading.Thread(target=one, daemon=True) for one in (self.leasing, self.finishing)]
        for thread in threads:
            thread.start()
        return threads

    def leasing(self) -> None:
        while not self.end.is_set():
            if not (free := SLOTS - len(self.running)):
                time.sleep(0.05)
                continue
            ask = partial(self.leases.lease, self.name, free, frozenset[str](), 1_000)
            grants = self.measured(WITH, ask, WITHOUT)
            self.running.extend((time.monotonic(), grant) for grant in grants or ())

    def finishing(self) -> None:
        while not self.end.is_set():
            for began, grant in list(self.running):
                age = time.monotonic() - began
                if age > JOB_S:
                    self.finish(grant)
                    self.running.remove((began, grant))
                elif age > JOB_S / 2 and grant.token not in self.beaten:
                    self.beat(grant)
            time.sleep(0.02)

    def beat(self, grant: Grant) -> None:
        self.beaten.add(grant.token)
        if self.measured("heartbeat", partial(self.leases.heartbeat, grant.job, grant.token)) is None:
            self.measured.fail("heartbeat refused")

    def finish(self, grant: Grant) -> None:
        self.objects.write_once(upload_path(grant.job, "report"), b'{"seconds": 1.0}')
        if self.measured("finish", partial(self.leases.complete, grant.job, grant.token, "passed")):
            self.ran[grant.job] += 1
        else:
            self.measured.fail("finish refused")


def graded(run: Run, workers: list[Worker], measured: Measured, dead: threading.Event) -> float:
    """Drive the scheduler until both grades close and return how long the large one took; it is pushed while the
    workers run the small one, and the first worker dies in the middle of it."""
    run.push(HEAD_B, lane="first")
    start, began = time.monotonic(), 0.0
    while time.monotonic() - start < LONGEST_S:
        ran, name = sum(sum(worker.ran.values()) for worker in workers), "pass"
        if ran > 150:
            dead.set()
        if not began and ran > 50:
            run.push(HEAD_A, lane="second")
            name, began = "pass that enqueues the grade", time.monotonic()
        measured(name, lambda: run.engine.tick(now_ms()))
        measured("load", lambda: run.engine.load(now_ms()))
        if began and not run.lab.client.smembers(scheduler.LIVE):
            return time.monotonic() - began
        time.sleep(scheduler.INTERVAL_S)
    return 0.0


def counting_refusals() -> list[int]:
    refused, commit = [0], Records.commit

    def counted(self: Records, step: Any) -> None:
        try:
            commit(self, step)
        except StateConflict:
            refused[0] += 1
            raise

    Records.commit = counted  # pyright: ignore[reportAttributeAccessIssue]
    return refused


def report(run: Run, workers: list[Worker], measured: Measured) -> dict[str, Any]:
    ran = sum((worker.ran for worker in workers), Counter[str]())
    grades = {"a": run.grade(HEAD_A), "b": run.grade(HEAD_B)}
    return {
        "conclusions": {name: held.conclusion for name, held in grades.items()},
        "outcomes": {
            name: dict(Counter(slot.outcome for slot in held.units.values())) for name, held in grades.items()
        },
        "finished": len(ran),
        "finished twice": sum(times > 1 for times in ran.values()),
        "pending": len(run.engine.queue.pending()),
        "leased": len(run.engine.queue.leased()),
        "failed": measured.failed.most_common(6),
        "took": measured.spread(),
    }


def main(where: str, url: str, folder: str, count: str) -> None:
    (client, environ), measured, refused = opened(where, url), Measured(), counting_refusals()
    objects = LocalObjects(Path(folder))
    plans = {HEAD_B: plan({"unit": units(0, 200)}), HEAD_A: plan({"unit": units(1_000, int(count))})}
    lab = Lab(client, objects, Inbox(), Expander(plans))
    run = Run(lab, lab.build(0, Policy()))
    run.engine.store = verdict_bus.opened(environ, client, objects)
    time_parts(run.engine, measured)
    done, dead = threading.Event(), threading.Event()
    leases = Leases(run.engine.queue, TTL_MS, now_ms, lambda ms: time.sleep(ms / 1000), 500)
    workers = [Worker(f"w{number}", leases, objects, measured, done if number else dead) for number in range(WORKERS)]
    threads = [thread for worker in workers for thread in worker.start()]
    took = graded(run, workers, measured, dead)
    done.set()
    dead.set()
    for thread in threads:
        thread.join(30)
    found = {"where": where, "units": int(count), "seconds of the large grade": round(took, 1)}
    print(json.dumps({**found, "commits refused": refused[0], **report(run, workers, measured)}), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
