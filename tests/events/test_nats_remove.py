"""A message removed by its sequence costs the server no rewrite of its storage block, but in a store of login records."""

import datetime
import functools
import json
import random
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from nats.errors import Error as NatsError

from scripts.events import nats, nats_payload, nats_sweep
from scripts.events.config import SCOPED_STATE_BUCKETS, BusConfig

from . import nats_server

pytestmark = pytest.mark.unit
LOGINS = ("hive-credentials", "swarm-login-records")
SETTLE_S = 30


@pytest.fixture
def bus(tmp_path: Path) -> Iterator[Any]:
    with nats_server.running(tmp_path / "nats") as url:
        opened: Any = nats.open_bus(BusConfig(backend="nats", url=url, scoped=True))
        try:
            yield opened
        finally:
            opened.close()


@pytest.fixture
def removals(bus: Any, monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether each removal the bus asks for from here on has the server erase the message."""
    asked: list[bool] = []
    request = bus._nc.request

    async def recorded(subject: str, payload: bytes = b"", *args: Any, **kwargs: Any) -> Any:
        if ".STREAM.MSG.DELETE." in subject:
            asked.append(not json.loads(payload).get("no_erase", False))
        return await request(subject, payload, *args, **kwargs)

    monkeypatch.setattr(bus._nc, "request", recorded)
    return asked


@pytest.mark.feature("state-key-removed-unerased")
@pytest.mark.parametrize(
    ("name", "erased"),
    [*((name, False) for name in (*SCOPED_STATE_BUCKETS, "scheduler")), *((name, True) for name in LOGINS)],
)
def test_only_a_store_of_login_records_has_a_removed_key_erased(
    bus: Any, removals: list[bool], name: str, erased: bool
) -> None:
    store = bus.for_swarm("crew").state(name)
    last = store.update("key", b"two", store.create("key", b"one"))
    store.create("other", b"kept")
    assert store.delete("key", last) == last
    assert removals == [erased, erased]
    assert (store.get("key"), store.get("other").value) == (None, b"kept")


@pytest.mark.feature("state-key-removed-unerased")
@pytest.mark.parametrize(("name", "erased"), [("inbox", False), *((name, True) for name in LOGINS)])
def test_the_sweep_has_only_the_parts_of_login_records_erased(
    bus: Any, removals: list[bool], monkeypatch: pytest.MonkeyPatch, name: str, erased: bool
) -> None:
    store = bus.for_swarm("crew").state(name)
    limit = bus._nc.max_payload - nats_payload.KV_HEADER_BUDGET
    value = random.Random(name).randbytes(bus._nc.max_payload)
    write = functools.partial(store._create_chunk, "never")
    staged = bus._loop.run(nats_payload.encode(write, value, limit, nats_payload.scope("never", 0)))
    monkeypatch.setattr(nats_payload, "IDLE", datetime.timedelta())
    nats_sweep.sweep(bus, lambda: True)
    assert removals == [erased, erased]
    with pytest.raises(ValueError, match="is missing"):
        bus._loop.run(nats_payload.decode(store._read_chunk, staged))


def _leader(bus: Any, stream: str, led: set[str]) -> str:
    """The server that leads the stream while every copy is current, else none; one in led is asked to hand it on."""
    try:
        cluster = bus._loop.run(bus._js.stream_info(stream)).cluster
        if not cluster.leader or not all(peer.current for peer in cluster.replicas):
            return ""
        if cluster.leader in led:
            other = next(peer.name for peer in cluster.replicas if peer.name not in led)
            asked = json.dumps({"placement": {"preferred": other}}).encode()
            bus._loop.run(bus._nc.request(f"$JS.API.STREAM.LEADER.STEPDOWN.{stream}", asked, timeout=5))
            return ""
        return cluster.leader
    except (NatsError, OSError) as error:
        print(f"{stream} has no leader yet: {error}")
        return ""


@pytest.mark.feature("state-key-removed-unerased")
def test_a_removed_key_is_gone_at_once_and_stays_gone_on_each_server_that_leads(tmp_path: Path) -> None:
    with nats_server.cluster(tmp_path / "cluster") as servers:
        buses: list[Any] = [
            nats.open_bus(BusConfig(backend="nats", url=url, scoped=True, replicas=3)) for url in servers
        ]
        try:
            stores = [opened.for_swarm("crew").state("inbox") for opened in buses]
            for number in range(20):
                stores[0].create(f"key{number}", b"held")
            for number in range(0, 20, 2):
                stores[0].delete(f"key{number}", stores[0].get(f"key{number}").revision)
                assert [store.get(f"key{number}") for store in stores] == [None] * 3
            stream, led = stores[0]._stream, set[str]()
            stop = time.monotonic() + SETTLE_S
            while len(led) < 3 and time.monotonic() < stop:
                if leader := _leader(buses[0], stream, led):
                    found = [number for number in range(20) if stores[1].get(f"key{number}") is not None]
                    assert found == list(range(1, 20, 2)), leader
                    led.add(leader)
                time.sleep(0.2)
            assert len(led) == 3, led
        finally:
            for opened in buses:
                opened.close()


@pytest.mark.feature("state-key-removed-unerased")
def test_the_space_of_removed_keys_comes_back(tmp_path: Path) -> None:
    folder = tmp_path / "nats"
    with nats_server.running(folder, on_disk=True) as url:
        bus: Any = nats.open_bus(BusConfig(backend="nats", url=url, scoped=True))
        try:
            store = bus.for_swarm("crew").state("inbox")
            pads = random.Random("pads")
            revisions = {f"key{number}": store.create(f"key{number}", pads.randbytes(500_000)) for number in range(60)}

            def used() -> int:
                return sum(file.stat().st_size for file in folder.rglob("*.blk") if store._stream in file.parts)

            full = used()
            for number, (key, revision) in enumerate(revisions.items()):
                if number % 6:
                    store.delete(key, revision)
            assert full > 60 * 500_000
            stop = time.monotonic() + SETTLE_S
            while used() >= full / 2 and time.monotonic() < stop:
                time.sleep(0.2)
            assert used() < full / 2, full
            assert [key for key in revisions if store.get(key)] == [f"key{number}" for number in range(0, 60, 6)]
        finally:
            bus.close()
