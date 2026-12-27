"""The largest allocation places of this ledger server process, traced only when LEDGER_HEAP_TRACE says how many frames
to keep for each allocation."""

import os
import socket
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .api.errors import APIError

SETTING = "LEDGER_HEAP_TRACE"
MAX_FRAMES = 10
PLACES = 25
ROOT = f"{Path(__file__).resolve().parents[2]}/"
STATM = Path("/proc/self/statm")
READING = threading.Lock()


def start(environ: Mapping[str, str] = os.environ) -> None:
    """Trace allocations from here on when the setting names 1 to 10 frames; any other value leaves tracing off."""
    asked = environ.get(SETTING, "")
    if asked not in map(str, range(1, MAX_FRAMES + 1)):
        return
    import tracemalloc

    tracemalloc.start(int(asked))


def resident_bytes() -> int | None:
    try:
        return int(STATM.read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except OSError:
        return None


def places() -> list[dict[str, Any]]:
    """The largest allocation places by size, each with its frames, the allocating line last."""
    import tracemalloc

    if not READING.acquire(blocking=False):
        raise APIError(503, "heap_busy", "Another heap read is running; ask again once it has answered")
    try:
        largest = tracemalloc.take_snapshot().statistics("traceback")[:PLACES]
    finally:
        READING.release()
    return [
        {
            "frames": [f"{frame.filename.removeprefix(ROOT)}:{frame.lineno}" for frame in place.traceback],
            "size_bytes": place.size,
            "count": place.count,
        }
        for place in largest
    ]


def read() -> dict[str, Any]:
    """This process, its memory and the time, with the largest allocation places while tracing is on."""
    import tracemalloc

    process = {"host": socket.gethostname(), "pid": os.getpid(), "rss_bytes": resident_bytes()}
    data = {"at": int(time.time() * 1000), "process": process, "setting": SETTING, "tracing": tracemalloc.is_tracing()}
    return {**data, "places": places()} if data["tracing"] else data
