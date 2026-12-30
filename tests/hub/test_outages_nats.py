"""The record the stream keeper leaves beside the gate, written and read on a real message server: the hub's outage
watch reads it through the swarm's records and quotes it in the item it leaves at the master seat."""

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import nats
import pytest

from scripts.events import memory
from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.events.record_names import BUCKET
from scripts.hive import nats_grant, presence, registry
from scripts.hub import outages
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering
from scripts.inbox.store import InboxStore
from scripts.stream_keeper import service
from scripts.stream_keeper.service import Keeper, Settings
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.events.nats_server import running
from tests.hive.test_nats_grant import _signed
from tests.hive.test_nats_grant import signer as signer
from tests.store_double import StoreDouble

RECORD = f"$KV.{BUCKET}.{outages.KEEPER_KEY}"
T0 = 1_000_000
MACHINE_FIELDS = presence.machine_fields
LED = {"leader": "nats-1", "taken_out": ["nats-0", "nats-2"], "kept": True}
SAID = (
    "Stream keeper: KV_swarm-records led (leader nats-1, taken out nats-0 nats-2, kept yes); KV_swarm-records opened."
)


def login(name: str, *may: str) -> dict[str, Any]:
    rights = {"publish": {"allow": [*may]}, "subscribe": {"allow": ["_INBOX.>"]}}
    return {"user": name, "password": name, "permissions": rights}


@contextmanager
def swarm(url: str) -> Iterator[RedisStore]:
    """The swarm's records on the server, made and opened, with one swarm and one hive in them."""
    bus = open_bus(BusConfig(backend="nats", url=url))
    try:
        records = Answering(bus, BUCKET)
        records.provision()
        records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        store = RedisStore(StoreClient(lambda: records))
        store.create(SwarmConfig("rig", "/repo", 1, 1))
        registry.update(store.redis, "hive-a", ["ui=no"])
        yield store
    finally:
        bus.close()


def mended(folder: Path, url: str) -> Keeper:
    """A keeper whose journal holds a repair that ended with the gate opened."""
    keeper = Keeper(Settings(url, {}, {}, folder / "rescue", "nats-server"))
    keeper.note("KV_swarm-records", "led", LED)
    keeper.note("KV_swarm-records", "opened")
    return keeper


def left(keeper: Keeper, url: str, **login: str) -> bool:
    """Whether the keeper left its record over a connection of its own."""

    async def leave() -> bool:
        client = await nats.connect(url, **login)
        try:
            return await keeper.leave(client)
        finally:
            await client.close()

    return asyncio.run(leave())


def beat(bus: Any, boot_s: int, heartbeat_ms: int) -> None:
    state = bus.state(presence.BUCKET)
    value = json.dumps({"heartbeat_ms": heartbeat_ms, "machine": "node-1", "booted_s": boot_s}).encode()
    entry = state.get("hive-a")
    if entry is None:
        state.create("hive-a", value)
    else:
        state.update("hive-a", value, entry.revision)


@pytest.mark.feature("keeper-leaves-its-record-beside-the-gate")
def test_the_hub_reads_the_record_the_keeper_left_on_a_real_server_and_quotes_it_in_the_outage_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outages.boot_clock, "read", lambda: None)
    monkeypatch.setattr(outages.boot_clock, "boot_id", lambda: "")
    with running(tmp_path / "nats") as url, swarm(url) as store:
        keeper = mended(tmp_path, url)

        assert left(keeper, url)

        assert json.loads(cast(bytes, outages.read_keeper(store))) == keeper.record()
        bus, now = cast(Any, memory.open_bus(BusConfig())), [T0]
        watching = outages.Outages(bus, lambda: now[0], store=store)
        beat(bus, 500, T0 - 1_000)
        watching.poll()
        beat(bus, 900, T0 + 5_000)
        now[0] += outages.POLL_MS
        watching.poll()
        items = InboxStore(store.redis).inbox("master@rig")
        assert len(items) == 1 and SAID in items[0].text


@pytest.mark.feature("outage-leaves-one-item-for-the-master")
def test_the_hubs_own_login_reads_the_beats_two_hives_left_with_theirs_and_opens_no_view_of_a_swarm(
    signer: nats_grant.Signer, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = BusConfig(backend="nats", url=signer.url, scoped=True)
    hub = cast(Any, open_bus(replace(config, credentials=_signed(signer, "hub", nats_grant.controller_claims()))))
    listed = replace(signer, member_swarms={"m1": ("rig",), "m2": ("rig",)})
    monkeypatch.setattr(presence, "machine_fields", MACHINE_FIELDS)
    try:
        hub.for_swarm("rig")
        for hive, member in (("hive-a", "m1"), ("hive-b", "m2")):
            monkeypatch.setattr(outages.boot_clock, "read", lambda hive=hive: (f"node-of-{hive}", 500))
            monkeypatch.setattr(outages.boot_clock, "boot_id", lambda hive=hive: f"boot-of-{hive}")
            own = open_bus(replace(config, provision=False, credentials=nats_grant.mint(listed, member)))
            try:
                presence.beat(own.for_swarm("rig"), hive, T0 - 1_000)
            finally:
                own.close()
        monkeypatch.setattr(outages.boot_clock, "read", lambda: None)
        store = RedisStore(StoreDouble())
        store.create(SwarmConfig("rig", "/repo", 1, 1))
        for hive in ("hive-a", "hive-b"):
            registry.update(store.redis, hive, ["ui=no"])
        monkeypatch.setattr(hub, "for_swarm", lambda swarm: pytest.fail(f"opened the view of {swarm}"))
        outages.Outages(hub, lambda: T0, store=store).poll()
        assert json.loads(hub.state(outages.BUCKET).get(outages.INDEX).value)["boots"] == {
            hive: {"machine": f"node-of-{hive}", "booted_s": 500, "boot_id": f"boot-of-{hive}"}
            for hive in ("hive-a", "hive-b")
        }
    finally:
        hub.close()


@pytest.mark.feature("keeper-leaves-its-record-beside-the-gate")
def test_a_login_that_may_write_that_one_key_leaves_the_record_and_one_that_may_not_is_told_in_the_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "RECORD_S", 1.0)
    users = [login("all", ">"), login("acts", RECORD), login("looks", f"$JS.API.STREAM.INFO.KV_{BUCKET}")]
    with running(tmp_path / "nats", authorization={"users": users}) as url:
        with swarm(url.replace("://", "://all:all@")) as store:
            looks = mended(tmp_path / "looks", url)

            assert not left(looks, url, user="looks", password="looks")

            assert outages.read_keeper(store) is None
            told = json.loads((tmp_path / "looks" / "rescue" / "journal.jsonl").read_text().splitlines()[-1])
            assert (told["stream"], told["step"]) == ("KV_swarm-records", "record not written")
            assert "TimeoutError" in told["why"]
            acts = mended(tmp_path / "acts", url)

            assert left(acts, url, user="acts", password="acts")

            assert json.loads(cast(bytes, outages.read_keeper(store))) == acts.record()
