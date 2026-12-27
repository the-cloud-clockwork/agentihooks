"""Throwaway probe: the cost of one removal, with the erase and without, on a store the size of the live inbox store."""

import json
import random
import statistics
import time
import warnings
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

from scripts.events import nats
from scripts.events.config import BusConfig

from . import nats_server

pytestmark = pytest.mark.unit
MESSAGES, BYTES = 500_000, 560


@pytest.mark.parametrize("copies", [1, 3])
def test_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copies: int) -> None:
    monkeypatch.setattr(nats_server, "storage", nullcontext)
    served = nats_server.running(tmp_path / "one", on_disk=True) if copies == 1 else nats_server.cluster(tmp_path / "c")
    with served as at:
        url = at if isinstance(at, str) else at[0]
        bus: Any = nats.open_bus(BusConfig(backend="nats", url=url, scoped=True, replicas=copies))
        store = bus.for_swarm("crew").state("inbox")
        stream, js = store._stream, bus._js
        body = random.Random(1).randbytes(BYTES)

        async def fill() -> int:
            began = held = 0
            while began < MESSAGES:
                for number in range(began, began + 5000):
                    await bus._nc.publish(store._subject(f"send.{number:064x}"), body)
                began += 5000
                await bus._nc.flush()
                while held < began - 20_000 or (began == MESSAGES and held < began):
                    held = (await js.stream_info(stream)).state.messages
            return held

        async def removed(sequence: int, no_erase: bool) -> float:
            asked = {"seq": sequence, **({"no_erase": True} if no_erase else {})}
            began = time.perf_counter()
            await js._api_request(f"$JS.API.STREAM.MSG.DELETE.{stream}", json.dumps(asked).encode(), timeout=30)
            return (time.perf_counter() - began) * 1000

        async def written(number: int) -> float:
            began = time.perf_counter()
            await js.publish(store._subject(f"later.{number}"), body)
            return (time.perf_counter() - began) * 1000

        began = time.monotonic()

        def run(work: Any) -> Any:
            return bus._loop.run(work)

        import asyncio

        assert asyncio.run_coroutine_threadsafe(fill(), bus._loop._loop).result(120) >= MESSAGES
        filled = time.monotonic() - began
        size = run(js.stream_info(stream)).state.bytes
        picks = random.Random(2).sample(range(1, MESSAGES - 1000), 160)
        shown = [f"{copies} copies, {size / 1e6:.0f} MB, {MESSAGES} messages, filled in {filled:.0f} s"]
        for turn in range(4):
            no_erase = bool(turn % 2)
            times = [run(removed(sequence, no_erase)) for sequence in picks[turn * 40 : turn * 40 + 40]]
            writes = [run(written(turn * 100 + number)) for number in range(20)]
            shown.append(
                f"{'without' if no_erase else 'with'} erase: median {statistics.median(times):.2f} ms, "
                f"p95 {sorted(times)[37]:.2f}, max {max(times):.2f}; a write after: {statistics.median(writes):.2f}"
            )
        bus.close()
        warnings.warn("PROBE " + " | ".join(shown), stacklevel=1)
