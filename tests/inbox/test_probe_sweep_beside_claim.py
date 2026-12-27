"""Measures the small reads and steps of a claim beside one round of the record sweep on one connection."""

import json
import statistics
import threading
import time
from pathlib import Path
from typing import Any

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.events.record_names import HEADS, PARTS
from scripts.inbox.record_store import Answering
from scripts.inbox.record_sweep import Sweeper
from scripts.inbox.records import Step, Write
from tests.events.nats_server import running

KEYS = 10_000
SPAN_S = 8.0


def claims(records: Answering, until: Any) -> dict[str, list[float]]:
    took: dict[str, list[float]] = {"one": [], "eight": [], "step": []}

    def step(staged: Step) -> None:
        staged.put("lock", (staged.get("lock") or b"")[:0] + b"held")

    while not until():
        for name, ask in (
            ("one", lambda: records.get(f"{HEADS}.k7")),
            ("eight", lambda: records.many([f"{HEADS}.k{n}" for n in range(8)])),
            ("step", lambda: records.run(step)),
        ):
            began = time.perf_counter()
            ask()
            took[name].append(1000 * (time.perf_counter() - began))
        time.sleep(0.02)
    return took


def said(took: dict[str, list[float]]) -> str:
    return ", ".join(f"{k} n={len(v)} median={statistics.median(v):.0f} max={max(v):.0f}" for k, v in took.items())


def test_probe(tmp_path: Path) -> None:
    lines: list[str] = []
    with running(tmp_path / "nats") as url:
        bus = open_bus(BusConfig(backend="nats", url=url))
        records = Answering(bus, "probe")
        records.provision()
        head = json.dumps({"g": "g", "k": "hash", "n": "x" * 300}).encode()
        records.load({f"{PARTS}.k{n}.g.1": Write(b"v" * 300) for n in range(KEYS)})
        records.load({f"{HEADS}.k{n}": Write(head) for n in range(KEYS)})
        for load in (False, True):
            stop = threading.Event()

            def busy() -> None:
                while not stop.is_set():
                    sum(range(2000))

            workers = [threading.Thread(target=busy, daemon=True) for _ in range(2 if load else 0)]
            for worker in workers:
                worker.start()
            ends = time.monotonic() + SPAN_S
            lines.append(f"busy={load} alone: {said(claims(records, lambda: time.monotonic() > ends))}")
            spent: list[float] = []

            def sweep() -> None:
                began = time.perf_counter()
                next(Sweeper(records)._pages(), None)
                spent.append(time.perf_counter() - began)

            sweeping = threading.Thread(target=sweep)
            sweeping.start()
            took = claims(records, lambda: not sweeping.is_alive())
            lines.append(f"busy={load} sweep page {spent[0]:.1f} s: {said(took)}")
            stop.set()
        bus.close()
    raise AssertionError("\n".join(["figures", *lines]))
