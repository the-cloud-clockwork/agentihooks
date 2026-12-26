"""Lab measurement, not meant to land: what one page of a read by sequence costs a nats-server and its other readers.

The claim to settle, off the live store: a direct read that names a start sequence, every subject and a batch is
answered without counting the names of the stream, so a copy of a whole stream may read by pages; the same page with a
narrower subject filter makes the server count names for each page.
"""

import asyncio
import json
import os
import statistics
import subprocess
import time
import warnings
from pathlib import Path

import pytest
from nats.aio.client import Client
from nats.js.api import DiscardPolicy, StreamConfig

from tests.lab.test_first_write_after_kill import START_DEADLINE_S, STORE_LIMIT, VERSIONS, _connected, _server

ASK_S = 120.0
STREAM = "KV_lab-pages"
PREFIX = "$KV.lab-pages."
NAMES = 200_000
VALUE_BYTES = 1000
WRITE_PAGE = 500
PAGE = 1000
PAGE_BYTES = 1 << 20
SINGLE_READS = 3000
FILTERED_PAGES = 12
BESIDE_S = 0.005


def _started(root: Path, store: Path, label: str, program: str) -> tuple[subprocess.Popen[bytes], str]:
    ports = root / f"ports-{label}"
    ports.mkdir(parents=True, exist_ok=True)
    config = root / f"{label}.conf"
    config.write_text(json.dumps({"jetstream": {"store_dir": str(store), "max_file_store": STORE_LIMIT}}))
    command = [program, "-c", str(config), "-a", "127.0.0.1", "-p", "-1", "--ports_file_dir", str(ports)]
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    stop = time.monotonic() + START_DEADLINE_S
    while time.monotonic() < stop:
        for found in ports.glob("*.ports"):
            try:
                url: str = json.loads(found.read_text())["nats"][0]
                return process, url
            except (json.JSONDecodeError, KeyError, IndexError):
                pass
        time.sleep(0.05)
    raise RuntimeError("nats-server did not publish its listener in time")


async def _filled(nc: Client) -> None:
    js = nc.jetstream(timeout=ASK_S)
    config = StreamConfig(
        name=STREAM,
        subjects=[f"{PREFIX}>"],
        max_msgs_per_subject=1,
        discard=DiscardPolicy.NEW,
        deny_delete=True,
        allow_direct=True,
    )
    await js.add_stream(config)
    value = os.urandom(VALUE_BYTES)
    for start in range(0, NAMES, WRITE_PAGE):
        names = range(start, min(start + WRITE_PAGE, NAMES))
        await asyncio.gather(*(js.publish(f"{PREFIX}k.item.{number:07d}", value, stream=STREAM) for number in names))


async def _page(nc: Client, first: int, subject: str) -> tuple[int, int, float]:
    """One page from sequence first on: the records it held, the last sequence and its seconds."""
    answers = await nc.subscribe(nc.new_inbox())
    asked = json.dumps({"seq": first, "next_by_subj": subject, "batch": PAGE, "max_bytes": PAGE_BYTES}).encode()
    began, held, last = time.monotonic(), 0, first - 1
    try:
        await nc.publish(f"$JS.API.DIRECT.GET.{STREAM}", asked, reply=answers.subject)
        while True:
            message = await answers.next_msg(timeout=ASK_S)
            headers = dict(message.headers or {})
            if "Status" in headers:
                return held, last, time.monotonic() - began
            held += 1
            last = int(headers["Nats-Sequence"])
    finally:
        await answers.unsubscribe()


async def _beside(nc: Client, done: asyncio.Event, waits: list[float]) -> None:
    body = json.dumps({"last_by_subj": f"{PREFIX}k.item.0000001"}).encode()
    while not done.is_set():
        began = time.monotonic()
        await nc.request(f"$JS.API.DIRECT.GET.{STREAM}", body, timeout=ASK_S)
        waits.append(time.monotonic() - began)
        await asyncio.sleep(BESIDE_S)


async def _paged(url: str, subject: str, most: int) -> tuple[int, int, list[float], float, float]:
    """Pages from the first sequence on: records, requests, the seconds of each page, all seconds and the longest wait of
    a reader beside them."""
    nc, other = await _connected(url), await _connected(url)
    waits: list[float] = []
    done = asyncio.Event()
    reader = asyncio.ensure_future(_beside(other, done, waits))
    began, first, records, pages = time.monotonic(), 1, 0, []
    while len(pages) < most:
        held, last, took = await _page(nc, first, subject)
        if not held:
            break
        records, first = records + held, last + 1
        pages.append(took)
    took = time.monotonic() - began
    done.set()
    await reader
    await nc.close()
    await other.close()
    return records, len(pages), pages, took, max(waits, default=0.0)


async def _single(url: str) -> float:
    nc = await _connected(url)
    began, first = time.monotonic(), 1
    for _ in range(SINGLE_READS):
        asked = json.dumps({"seq": first, "next_by_subj": ">"}).encode()
        message = await nc.request(f"$JS.API.DIRECT.GET.{STREAM}", asked, timeout=ASK_S)
        first = int(dict(message.headers or {})["Nats-Sequence"]) + 1
    took = time.monotonic() - began
    await nc.close()
    return took / SINGLE_READS


async def _measured(url: str) -> tuple[list[str], int]:
    nc = await _connected(url)
    await _filled(nc)
    await nc.close()
    one = await _single(url)
    records, requests, pages, took, beside = await _paged(url, ">", NAMES)
    narrow = await _paged(url, f"{PREFIX}k.>", FILTERED_PAGES)
    rows = [
        f"one record a request: {one * 1000:.3f} ms a record, {one * NAMES:.0f} s for {NAMES} records",
        f"pages of every subject: {records} records in {requests} requests, {took:.1f} s,"
        f" a page {statistics.median(pages) * 1000:.1f} ms in the middle and {max(pages) * 1000:.1f} ms at most,"
        f" longest read beside {beside * 1000:.1f} ms",
        f"pages of a narrower filter: {narrow[0]} records in {narrow[1]} requests,"
        f" a page {statistics.median(narrow[2]) * 1000:.1f} ms in the middle and {max(narrow[2]) * 1000:.1f} ms at most,"
        f" longest read beside {narrow[4] * 1000:.1f} ms",
    ]
    nc = await _connected(url)
    js, value = nc.jetstream(timeout=ASK_S), os.urandom(VALUE_BYTES)
    for start in range(0, NAMES // 5, WRITE_PAGE):
        names = range(start, start + WRITE_PAGE)
        await asyncio.gather(*(js.publish(f"{PREFIX}k.item.{number:07d}", value, stream=STREAM) for number in names))
    await nc.close()
    again = await _paged(url, ">", NAMES)
    rows.append(
        f"pages of every subject after a fifth of the names was rewritten: {again[0]} records in {again[1]} requests,"
        f" {again[3]:.1f} s, a page {statistics.median(again[2]) * 1000:.1f} ms in the middle and"
        f" {max(again[2]) * 1000:.1f} ms at most, longest read beside {again[4] * 1000:.1f} ms"
    )
    return rows, records


def test_a_page_of_every_subject_is_answered_without_counting_names(tmp_path: Path) -> None:
    table: list[str] = []
    read: dict[str, int] = {}
    for version in VERSIONS:
        program = _server(tmp_path, version)
        if not program:
            pytest.fail(f"nats-server {version} could not be fetched")
        process, url = _started(tmp_path, tmp_path / f"store-{version}", version, program)
        try:
            rows, read[version] = asyncio.run(_measured(url))
        finally:
            process.terminate()
            process.wait(60)
        table += [f"{version} | {row}" for row in rows]
    text = "\n".join(table)
    warnings.warn(f"the cost of a page, {NAMES} names of {VALUE_BYTES} bytes:\n{text}", stacklevel=1)
    for version, records in read.items():
        assert records == NAMES, f"{version}: pages of every subject held {records} of {NAMES} records\n{text}"
