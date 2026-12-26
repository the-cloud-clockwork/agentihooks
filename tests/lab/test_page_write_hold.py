"""Lab measurement, not meant to land: how long a write waits beside pages read by sequence on a store of live size.

The claim to settle, off the live store: on a stream of one message a subject that holds deleted records the server goes
over its whole table of names at the start of every page, with the store locked for reading. A writer beside one walker
that reads pages shows what that costs at 1.37 million names.
"""

import asyncio
import os
import statistics
import time
import warnings
from pathlib import Path

import pytest
from nats.aio.client import Client
from nats.js.api import DiscardPolicy, StreamConfig

from tests.lab.test_first_write_after_kill import _connected, _server
from tests.lab.test_page_read_cost import ASK_S, PREFIX, STREAM, WRITE_PAGE, _page, _started

VERSION = "v2.15.4"
NAMES = 1_370_000
VALUE_BYTES = 1100
RATE = 20 << 20
WRITE_EACH_S = 0.02
ALONE_S = 15.0
UNPACED_S = 30.0


async def _stored(nc: Client, first: int, last: int) -> None:
    js, value = nc.jetstream(timeout=ASK_S), os.urandom(VALUE_BYTES)
    for start in range(first, last, WRITE_PAGE):
        names = range(start, min(start + WRITE_PAGE, last))
        await asyncio.gather(*(js.publish(f"{PREFIX}k.item.{number:07d}", value, stream=STREAM) for number in names))


async def _writer(nc: Client, done: asyncio.Event, waits: list[float]) -> None:
    js, value, number = nc.jetstream(timeout=ASK_S), os.urandom(VALUE_BYTES), 0
    while not done.is_set():
        began = time.monotonic()
        await js.publish(f"{PREFIX}w.item.{number % 1000:04d}", value, stream=STREAM)
        waits.append(time.monotonic() - began)
        number += 1
        await asyncio.sleep(WRITE_EACH_S)


async def _beside(url: str, seconds: float, paced: bool | None) -> tuple[list[float], list[float], int]:
    """The waits of a writer for seconds, alone when paced is None, else beside one walker of pages: its page times and
    the records it read."""
    writing, reading = await _connected(url), await _connected(url)
    waits: list[float] = []
    pages: list[float] = []
    done = asyncio.Event()
    writer = asyncio.ensure_future(_writer(writing, done, waits))
    ends, first, records = time.monotonic() + seconds, 1, 0
    while time.monotonic() < ends:
        if paced is None:
            await asyncio.sleep(0.5)
            continue
        held, last, took = await _page(reading, first, ">")
        if not held:
            break
        pages.append(took)
        records, first = records + held, last + 1
        if paced:
            await asyncio.sleep(max(held * VALUE_BYTES / RATE - took, 0.0))
    done.set()
    await writer
    await writing.close()
    await reading.close()
    return waits, pages, records


def _said(what: str, waits: list[float], pages: list[float], records: int) -> str:
    ordered = sorted(waits)
    high = ordered[int(len(ordered) * 0.99)] if ordered else 0.0
    row = (
        f"{what}: {len(waits)} writes, a write {statistics.median(waits) * 1000:.1f} ms in the middle,"
        f" {high * 1000:.1f} ms at the 99th of a hundred and {max(waits) * 1000:.1f} ms at most"
    )
    if pages:
        row += (
            f"; {records} records in {len(pages)} pages, a page {statistics.median(pages) * 1000:.1f} ms in the middle"
            f" and {max(pages) * 1000:.1f} ms at most"
        )
    return row


async def _measured(url: str) -> list[str]:
    nc = await _connected(url)
    config = StreamConfig(
        name=STREAM,
        subjects=[f"{PREFIX}>"],
        max_msgs_per_subject=1,
        discard=DiscardPolicy.NEW,
        deny_delete=True,
        allow_direct=True,
    )
    await nc.jetstream(timeout=ASK_S).add_stream(config)
    await _stored(nc, 0, NAMES)
    await _stored(nc, 0, NAMES // 5)
    await nc.close()
    rows = [_said("a writer alone", *await _beside(url, ALONE_S, None))]
    whole = NAMES * VALUE_BYTES / RATE * 1.5
    rows.append(_said("beside one walker at 20 MB a second", *await _beside(url, whole, True)))
    rows.append(_said("beside one walker that never pauses", *await _beside(url, UNPACED_S, False)))
    return rows


def test_a_write_beside_pages_at_live_size(tmp_path: Path) -> None:
    program = _server(tmp_path, VERSION)
    if not program:
        pytest.fail(f"nats-server {VERSION} could not be fetched")
    process, url = _started(tmp_path, tmp_path / "store", VERSION, program)
    try:
        rows = asyncio.run(_measured(url))
    finally:
        process.terminate()
        process.wait(120)
    text = "\n".join(f"{VERSION} | {row}" for row in rows)
    warnings.warn(
        f"a write beside pages, {NAMES} names of {VALUE_BYTES} bytes, a fifth rewritten:\n{text}", stacklevel=1
    )
    assert len(rows) == 3, text
