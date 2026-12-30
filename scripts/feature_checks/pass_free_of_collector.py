"""Live check that a finished tick pass queues its readings and a flush and never waits for the collector, asked of the
installed metrics over a telemetry queue nobody empties."""

import time
from importlib import import_module
from queue import Queue
from threading import Event
from typing import Any
from unittest.mock import patch

SLUG = "probe"
HELD_S = 2.0


def free() -> bool:
    """Whether the pass ends well before the time a flush may wait, with its duration, its end and one flush queued."""
    otel: Any = import_module("hooks.observability.otel")
    metrics: Any = import_module("scripts.tick.metrics")
    queued: Queue[tuple[Any, ...]] = Queue()
    with (
        patch.object(otel, "_q", queued),
        patch.object(otel, "_initialized", True),
        patch.object(otel, "_counts", dict[tuple[str, str, str], int]()),
        patch.object(otel, "_flush_waits", Event()),
        patch.object(otel, "FLUSH_TIMEOUT_SEC", HELD_S),
    ):
        started = time.monotonic()
        metrics.pass_finished(SLUG, {"outcome": "success", "wall_s": 1.0, "end_ms": 1000})
        took = time.monotonic() - started
    return took < HELD_S / 2 and [op[0] for op in queued.queue] == ["histogram", "gauge", "flush"]
