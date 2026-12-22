"""Throwaway: two listings of far more than 32 MiB at once on one connection, with and without the limit of one."""

import asyncio
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scripts.events import nats_batch
from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox.records import Records, Write, key_of
from tests.events.nats_server import running

ROWS = 60_000


@pytest.fixture(scope="module")
def loaded(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    with running(tmp_path_factory.mktemp("two") / "nats") as url:
        bus = open_bus(BusConfig(backend="nats", url=url))
        both = [Records(bus, name) for name in ("one", "two")]
        for records in both:
            records.provision()
            records.load({key_of("row", str(number)): Write(b"." * 1000) for number in range(ROWS)})
        yield url
        bus.close()


@pytest.mark.timeout(280)
@pytest.mark.parametrize("turn", range(3))
@pytest.mark.parametrize("limited", [False, True])
def test_read(loaded: str, monkeypatch: pytest.MonkeyPatch, limited: bool, turn: int, tmp_path: Path) -> None:
    if not limited:
        monkeypatch.setattr(nats_batch, "room", lambda *_: asyncio.Semaphore(1000))
    bus = open_bus(BusConfig(backend="nats", url=loaded))
    begun = time.monotonic()
    found: list[str] = []
    try:
        with ThreadPoolExecutor(3) as pool:
            for each in [pool.submit(Records(bus, name).under, "row") for name in ("one", "two", "one")]:
                try:
                    found.append(str(len(each.result())))
                except Exception as error:
                    found.append(f"{type(error).__name__}: {error}")
        cuts = bus._nc.stats["reconnects"]
    finally:
        bus.close()
    pytest.fail(f"COUNTED limited={limited}: {found} reconnects {cuts} in {time.monotonic() - begun:.1f} s")
