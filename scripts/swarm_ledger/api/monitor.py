"""The HOME resource monitor: every agent on each hive, masters included, CPU and memory from each live
hive's headroom reading, running swarms, and the quota each swarm's front door master runs on."""

import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from typing import Any

from scripts.storage.errors import StoreError
from scripts.swarm_ledger import ports

from . import resources
from .errors import APIError
from .services import Services

SwarmError = ports.swarm().store.SwarmError
HARNESSES = ("claude", "codex")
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


def added(measured: dict[str, Any]) -> tuple[float, float, int, int]:
    """What a masters member adds to its hive's machine: only what limits of its own hold, since the machine counts once
    already."""
    used, cores, used_mb, total_mb = capacity(measured)
    own_cpus, own_memory = "pod_cpus" in measured, "pod_total_mb" in measured
    return (
        used if own_cpus else 0,
        cores if own_cpus else 0,
        used_mb if own_memory else 0,
        total_mb if own_memory else 0,
    )


def labels(live: list[dict[str, Any]]) -> dict[str, str]:
    """Each live hive's row name by hive id: the name the hive registry holds, the one hive list prints, and its
    member names instead when another live hive shares that name and it has members. Hives with no name yet all stay
    unnamed."""
    # Important operator order. Do not change. Every hive carries a random four character code like jr63, on the page,
    # in herdr and everywhere else, every time. Never a number or a count.
    base = {hive["id"]: hive["name"] for hive in live}
    shared = Counter(name for name in base.values() if name != ports.hive().hive_names.UNNAMED)
    named = {hive["id"]: ", ".join(sorted(hive.get("members") or {})) for hive in live}
    return {hive: named[hive] if shared[name] > 1 and named[hive] else name for hive, name in base.items()}


def seats(
    store: object,
    hives: list[dict[str, Any]],
    live: list[dict[str, Any]],
    readings: Mapping[str, dict[str, Any] | None] | None = None,
) -> list[tuple[str, str, dict[str, int]]]:
    """The agents of each hive by harness, as the hive reports count them from its headroom reading and the records of
    every swarm, masters included: one entry per live hive, empty where no agent runs, then one per other hive that
    has agents, under its registered name or, when the registry does not know it, as an unnamed hive. A hive's masters
    member has no entry of its own: its agents are its hive's, which is shown while either of the two is live."""
    names = {hive["id"]: hive["name"] for hive in hives} | labels(live)
    # Important operator order. Do not change. A hive always shows the total of its agents. An agent counts as
    # running from the moment it is triggered and its new Claude or Codex session starts, even while it still
    # reads its instructions. Never any mathematics on this page.
    counted = ports.hive().reports.census(
        {hive["id"]: (readings or {}).get(hive["id"]) for hive in (*live, *hives)},
        (agent for slug in store.slugs() for agent in store.agents(slug)),
    )
    inside = ports.hive().fold.owners(store.redis, hives)
    counted = ports.hive().fold.summed(counted, inside)
    unnamed, shown = ports.hive().hive_names.UNNAMED, {inside.get(hive["id"], hive["id"]) for hive in live}
    return [
        (hive, names.get(hive, unnamed), counts)
        for hive, counts in counted.items()
        if hive in shown or sessions(counts)
    ]


def sessions(counts: dict[str, int]) -> int:
    """Every seat counted, out of counts by harness: those triggered and running, whatever their harness."""
    return sum(counts.values())


def headed(hives: list[dict[str, Any]]) -> frozenset[str]:
    """The ids of the hives that host the operator's interface, by their records."""
    return frozenset(hive["id"] for hive in hives if hive.get("ui") == "yes")


def tally(
    machines: list[tuple[str, str, dict[str, int]]], first: frozenset[str] = frozenset()
) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """Agent totals and one row per machine under its name, the ids in first on top. Totals and rows count every
    seat triggered and running, starting and launching ones included; the split names claude and codex only, so it
    adds up to the total only once every running seat's harness is known."""
    summed: Counter[str] = Counter()
    for _, _, counts in machines:
        summed.update(counts)
    split = {harness: summed[harness] for harness in HARNESSES}
    agents = {"total": sessions(summed), "of": len(machines), **split}
    ordered = sorted(machines, key=lambda machine: (machine[0] not in first, machine[1], machine[0]))
    return agents, [{"name": name, "agents": sessions(counts)} for _, name, counts in ordered]


def view(store: object, now_ms: int) -> dict:
    registry, headroom = ports.hive().registry, ports.hive().headroom
    running = sum(store.config(slug).state == "running" for slug in store.slugs())
    called = ports.hive().hive_names.called
    hives = [{**hive, "name": called(store.redis, hive)} for hive in registry.hives(store.redis)]
    live = [hive for hive in hives if registry.live(hive, now_ms)]
    readings = {hive["id"]: headroom.read(store.redis, hive["id"], now_ms) for hive in hives}
    inside = ports.hive().fold.owners(store.redis, hives)
    unread = {inside.get(hive["id"], hive["id"]) for hive in live if readings[hive["id"]] is None}
    measured = {inside.get(hive["id"], hive["id"]) for hive in live} - unread
    loads = [
        added(reading) if hive["id"] in inside else capacity(reading)
        for hive in live
        if (reading := readings[hive["id"]]) is not None
    ]
    agents, rows = tally(seats(store, hives, live, readings), headed(hives))
    used, cores, used_mb, total_mb = (sum(column) for column in zip(*loads)) if loads else (0, 0, 0, 0)
    return {
        "agents": agents,
        "swarms": {"running": running},
        "hives": {"live": len(rows), "measured": len(measured), "rows": rows},
        "cpu": {"used": round(used, 1), "cores": round(cores, 1)},
        "memory": {"used_mb": used_mb, "total_mb": total_mb},
        "masters": ports.swarm().front_door.quotas(store),
    }


def refusal(error: Exception) -> APIError:
    if isinstance(error, SwarmError):
        return APIError(503, "storage_error", str(error))
    if isinstance(error, StoreError):
        return APIError(503, "storage_error", "The swarm store is unreachable")
    return APIError(500, "storage_error", "Resource could not be read or written")


@dataclass
class Attempt:
    """One background read, and why it gave no reading once it ended without one."""

    ended: Event = field(default_factory=Event)
    refused: APIError | None = None


class Readings:
    """The last reading this process took of the swarm store, and the one background read that takes the next."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock, self._lock = clock, Lock()
        self._held: tuple[float, dict[str, Any]] | None = None
        self._running: Attempt | None = None

    def answer(self, read: Callable[[], dict[str, Any]]) -> tuple[dict[str, Any], int]:
        """The stored reading and its age in milliseconds, at once; one older than EVERY_S also starts the next read.
        A process with no reading yet waits FIRST_S at most, then raises why there is none."""
        with self._lock:
            held, attempt = self._held, self._running
            if attempt is None and (held is None or self._clock() - held[0] >= EVERY_S):
                attempt = Attempt()
                Thread(target=self.take, args=(read, attempt), name="monitor-reading", daemon=True).start()
                self._running = attempt
        if held is None and attempt is not None:
            attempt.ended.wait(FIRST_S)
            held = self._held
        if held is None:
            raise (attempt and attempt.refused) or APIError(503, "storage_error", FIRST)
        started, data = held
        return data, int((self._clock() - started) * 1000)

    def take(self, read: Callable[[], dict[str, Any]], attempt: Attempt) -> None:
        """Take one reading and store it under the moment it began; a failed one leaves the stored reading as it is."""
        started, ended = self._clock(), "stopped"
        try:
            self._held = started, read()
            ended = "took"
        except Exception as error:
            attempt.refused = refusal(error)
            ended = f"failed with {type(error).__name__}: {error} after"
        finally:
            with self._lock:
                self._running = None
            attempt.ended.set()
            took = self._clock() - started
            sys.stderr.write(f"{time.strftime('%H:%M:%S')} monitor reading {ended} {took:.2f}s\n")


READINGS = Readings()


def route(services: Services) -> dict[str, Any]:
    data, age_ms = READINGS.answer(lambda: view(services.swarm.store(), int(time.time() * 1000)))
    return {"data": data, "age_ms": age_ms, "revision": resources.revision(data)}
