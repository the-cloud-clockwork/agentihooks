import asyncio
import hashlib
import json
import random
import time
import warnings
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import verdict_bus
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.store import Verdict
from scripts.ci_lab.units import Unit
from scripts.events import nats
from scripts.events.config import BusConfig
from tests.ci_lab.test_scheduler import fake_redis
from tests.events import nats_server

HELD = {"static": 200_000, "test": 420_000, "stats": 10_000, "mutant": 1_000}
PLACED = {"static": 600, "test": 3_700, "stats": 180, "mutant": 20}
MISSING = 200


def name(kind: str, number: int) -> str:
    return f"{kind}-v1-{hashlib.sha256(f'{kind}{number}'.encode()).hexdigest()}"


async def fill(js: Any, entries: list[tuple[str, str]]) -> None:
    async def write(kind: str, key: str) -> None:
        bucket = verdict_bus.AGED if kind in ("static", "test") else verdict_bus.KEPT
        value = {"flaky": False, "key": key, "kind": kind, "passed": True, "seconds": 1234.5678901234}
        await js.publish(f"$KV.{bucket}.{kind}.{key}", json.dumps(value, sort_keys=True).encode())

    for start in range(0, len(entries), 4000):
        await asyncio.gather(*(write(*entry) for entry in entries[start : start + 4000]))


@pytest.mark.feature("lab-verdict-bus")
@pytest.mark.timeout(840)
def test_the_lab_reads_its_largest_grade_from_a_bucket_above_the_production_size(tmp_path: Path) -> None:
    lines: list[str] = []
    entries = [(kind, name(kind, number)) for kind, count in HELD.items() for number in range(count)]
    with nats_server.running(tmp_path / "jetstream") as url:
        environ = {verdict_bus.SWITCH: "true", "AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": url}
        assert [line.rpartition(" ")[2] for line in verdict_bus.buckets(environ)] == ["created", "created"]
        bus = nats.open_bus(BusConfig(url=url))
        try:
            for start in range(0, len(entries), 20_000):
                bus._loop.run(fill(bus._js, entries[start : start + 20_000]))
            for bucket in (verdict_bus.AGED, verdict_bus.KEPT):
                state = bus._loop.run(bus._js.stream_info(f"KV_{bucket}")).state
                lines.append(f"{bucket} holds {state.messages} entries, {state.bytes} bytes")
        finally:
            bus.close()
        store = verdict_bus.opened(environ, fake_redis(), LocalObjects(tmp_path / "objects"))
        chosen = random.Random(1)
        units = [
            Unit(kind, name(kind, number), ("one",))
            for kind, count in PLACED.items()
            for number in chosen.sample(range(HELD[kind]), count)
        ]
        units += [Unit("test", name("test", HELD["test"] + number), ("one",)) for number in range(MISSING)]
        for attempt in range(3):
            since = time.perf_counter()
            lookup = store.reader(units)
            spent = time.perf_counter() - since
            found = [lookup(unit.kind, unit.key) for unit in units]
            lines.append(f"grade of {len(units)} units, read {attempt}: {spent:.3f} s, {found.count(None)} missing")
            assert spent < 10
            assert found == [
                *(Verdict(unit.kind, unit.key, True, False, 1234.5678901234) for unit in units[:-MISSING]),
                *[None] * MISSING,
            ]
        since = time.perf_counter()
        singles = [store.get(unit.kind, unit.key) for unit in units[::20]]
        lines.append(f"{len(singles)} single reads: {time.perf_counter() - since:.3f} s")
        written = [
            Verdict("test", name("test", HELD["test"] + 1000 + number), True, False, 1.0) for number in range(50)
        ]
        since = time.perf_counter()
        assert all(store.put(verdict, {}, b"") for verdict in written)
        lines.append(f"50 puts: {time.perf_counter() - since:.3f} s")
        assert [store.get("test", verdict.key) for verdict in written] == written
    warnings.warn("; ".join(lines), stacklevel=1)
