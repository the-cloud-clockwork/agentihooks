"""The HOME resource monitor: registered swarm seats on each hive, masters included, CPU and memory from each live
hive's headroom reading, running swarms, and the quota each swarm's front door master runs on."""

import sys
import time
from collections import Counter
from collections.abc import Callable
from threading import Event, Lock, Thread
from typing import Any, cast

from redis import RedisError

from scripts.swarm_ledger import ports

from . import resources
from .errors import APIError
from .services import Services

SwarmError = ports.swarm().store.SwarmError
HARNESSES = ("claude", "codex")
LOCAL = "swarm-master"
EVERY_S = 5.0
FIRST_S = 1.5
FIRST = "The first reading of the swarm store is still being taken"


def capacity(measured: dict) -> tuple[float, float, int, int]:
    """Cores in use, cores available, MiB in use and MiB available on one hive, held to its pod limits."""
    cores, used = measured["cpus"], min(measured["load5"], measured["cpus"])
    if "pod_cpus" in measured:
        cores = min(cores, measured["pod_cpus"])
        used = min(measured.get("pod_load", used), cores)
    total, available = measured["total_mb"], measured["available_mb"]
    if "pod_total_mb" in measured and "pod_available_mb" in measured:
        total, available = min(total, measured["pod_total_mb"]), min(available, measured["pod_available_mb"])
    return used, cores, max(total - available, 0), total


def labels(live: list[dict[str, Any]]) -> dict[str, str]:
    """Each live hive's row name by hive id: the name the hive registry holds, the one hive list prints, and its
    member names instead when another live hive shares that name and it has members."""
    base = {hive["id"]: hive["name"] for hive in live}
    shared = Counter(base.values())
    named = {hive["id"]: ", ".join(sorted(hive.get("members") or {})) for hive in live}
    return {hive: named[hive] if shared[name] > 1 and named[hive] else name for hive, name in base.items()}


def seats(
    store: object, hives: list[dict[str, Any]], live: list[dict[str, Any]]
) -> list[tuple[str, str, dict[str, int]]]:
    """Registered seats of every swarm, masters included and finished ones left out, by the hive each runs on and the
    harness it records, an empty name for none: one entry per live hive, empty where no seat runs, then one per other
    hive a seat names, under its registered name or, when the registry does not know it, its id."""
    here, host = ports.swarm().commands.hive_id(), ports.hive().reports.host
    names = {hive["id"]: hive["name"] for hive in hives} | labels(live)
    counted: dict[str, dict[str, int]] = {hive["id"]: {} for hive in live}
    for slug in store.slugs():
        for agent in store.agents(slug):
            if agent.state == "finished":
                continue
            counts = counted.setdefault(agent.hive or host(agent) or here, {})
            counts[agent.harness] = counts.get(agent.harness, 0) + 1
    return [(hive, names.get(hive, hive), counts) for hive, counts in counted.items()]


def tally(machines: list[tuple[str, str, dict[str, int]]]) -> tuple[dict, list[dict]]:
    """Agent totals and one row per machine under its name, swarm-master first. Totals and rows count every harness;
    the split names claude and codex only."""
    totals = {harness: sum(counts.get(harness, 0) for _, _, counts in machines) for harness in HARNESSES}
    agents = {"total": sum(sum(counts.values()) for _, _, counts in machines), "of": len(machines), **totals}
    ordered = sorted(machines, key=lambda machine: (machine[1] != LOCAL, machine[1], machine[0]))
    return agents, [{"name": name, "agents": sum(counts.values())} for _, name, counts in ordered]


def view(store: object, now_ms: int) -> dict:
    registry, headroom = ports.hive().registry, ports.hive().headroom
    running = sum(store.config(slug).state == "running" for slug in store.slugs())
    hives = registry.hives(store.redis)
    live = [hive for hive in hives if registry.live(hive, now_ms)]
    readings = {hive["id"]: headroom.read(store.redis, hive["id"], now_ms) for hive in live}
    measured = [reading for reading in readings.values() if reading is not None]
    agents, rows = tally(seats(store, hives, live))
    used, cores, used_mb, total_mb = (
        (sum(column) for column in zip(*map(capacity, measured))) if measured else (0, 0, 0, 0)
    )
    return {
        "agents": agents,
        "swarms": {"running": running},
        "hives": {"live": len(rows), "measured": len(measured), "rows": rows},
        "cpu": {"used": round(used, 1), "cores": round(cores, 1)},
        "memory": {"used_mb": used_mb, "total_mb": total_mb},
        "masters": ports.swarm().front_door.quotas(store),
    }


def reading(services: Services) -> dict:
    try:
        return view(services.swarm.store(), int(time.time() * 1000))
    except SwarmError as exc:
        raise APIError(503, "storage_error", str(exc)) from None
    except RedisError as exc:
        raise APIError(503, "storage_error", "The swarm store is unreachable") from exc


class Readings:
    """The last reading this process took of the swarm store, and the one background read that takes the next."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock, self._lock = clock, Lock()
        self._held: tuple[float, dict] | None = None
        self._refused: APIError | None = None
        self._running: Event | None = None

    def answer(self, read: Callable[[], dict]) -> tuple[dict, int]:
        """The stored reading and its age in milliseconds, at once; one older than EVERY_S also starts the next read.
        A process with no reading yet waits FIRST_S at most, then raises why there is none."""
        with self._lock:
            if self._running is None and (self._held is None or self._clock() - self._held[0] >= EVERY_S):
                running = Event()
                Thread(target=self.take, args=(read, running), name="monitor-reading", daemon=True).start()
                self._running, self._refused = running, None
            held, first = self._held, self._running
        if held is None and first is not None:
            first.wait(FIRST_S)
            with self._lock:
                held, refused = self._held, self._refused
            if held is None:
                raise refused or APIError(503, "storage_error", FIRST)
        started, data = cast(tuple[float, dict], held)
        return data, int((self._clock() - started) * 1000)

    def take(self, read: Callable[[], dict], done: Event) -> None:
        """Take one reading and store it under the moment it began; a failed one leaves the stored reading as it is."""
        started, held, refused, failed = self._clock(), None, None, ""
        try:
            held = (started, read())
        except APIError as exc:
            refused, failed = exc, f"{type(exc.__cause__ or exc).__name__}: {exc.__cause__ or exc}"
        except Exception as exc:
            refused = APIError(500, "storage_error", "Resource could not be read or written")
            failed = f"{type(exc).__name__}: {exc}"
        took = self._clock() - started
        with self._lock:
            self._held, self._refused, self._running = held or self._held, refused, None
        done.set()
        ended = f"failed after {took:.2f}s: {failed}" if failed else f"took {took:.2f}s"
        sys.stderr.write(f"{time.strftime('%H:%M:%S')} monitor reading {ended}\n")


READINGS = Readings()


def route(services: Services) -> dict:
    data, age_ms = READINGS.answer(lambda: reading(services))
    return {"data": data, "age_ms": age_ms, "revision": resources.revision(data)}
