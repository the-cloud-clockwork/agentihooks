"""The JetStream part of the swarm backup against real nats servers: capture, restore, verify and planted faults."""

import asyncio
import base64
import json
from collections.abc import Iterator
from pathlib import Path

import nats
import pytest
from nats.js import api

from hooks.memory import archive
from scripts.swarm_v2 import backup, backup_jetstream
from tests.events import nats_server

pytestmark = pytest.mark.unit

EVENTS = "AGENTIHOOKS-DRILL"
BUCKET = "drill-state"
STATE = f"KV_{BUCKET}"
FOREIGN = "FOREIGN"
READER = "drill-reader"
NOW = 1796400000.0


@pytest.fixture
def source(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "source") as url:
        asyncio.run(_seed(url))
        yield url


@pytest.fixture
def target(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "target") as url:
        yield url


@pytest.fixture
def store(tmp_path: Path) -> archive.ObjectStore:
    return archive.ObjectStore(tmp_path / "archive")


async def _seed(url: str) -> None:
    client = await nats.connect(url)
    js = client.jetstream()
    await js.add_stream(name=EVENTS, subjects=["drill.>"])
    for index in range(1, 8):
        await js.publish(f"drill.event.{index}", f"event {index}".encode(), headers={"Nats-Msg-Id": f"event-{index}"})
    await js.delete_msg(EVENTS, 3)
    await js.delete_msg(EVENTS, 7)
    await js.purge_stream(EVENTS, seq=2)
    await js.add_consumer(EVENTS, api.ConsumerConfig(durable_name=READER, filter_subject="drill.event.>"))
    kv = await js.create_key_value(bucket=BUCKET, history=1)
    await kv.put("alpha", b"1")
    await kv.put("alpha", b"2")
    revision = await kv.put("beta", b"3")
    await kv.put("gamma", b"4")
    await kv.delete("gamma")
    await kv.update("beta", b"5", last=revision)
    await js.add_stream(name=FOREIGN, subjects=["foreign.>"])
    await js.publish("foreign.one", b"x")
    await client.close()


async def _owned_stream(url: str, name: str, subject: str) -> None:
    client = await nats.connect(url)
    js = client.jetstream()
    await js.add_stream(name=name, subjects=[subject])
    await js.publish(subject.replace(">", "stale"), b"stale")
    await client.close()


async def _restored(url: str) -> dict:
    client = await nats.connect(url)
    js = client.jetstream()
    events = await js.stream_info(EVENTS)
    message = await js.get_msg(EVENTS, 4)
    kv = await js.key_value(BUCKET)
    alpha = await kv.get("alpha")
    beta = await kv.get("beta")
    consumer = await js.consumer_info(EVENTS, READER)
    names = sorted(info.config.name or "" for info in await js.streams_info())
    await client.close()
    return {
        "events": (events.state.first_seq, events.state.last_seq, events.state.messages),
        "header": (message.headers or {}).get("Nats-Msg-Id"),
        "data": message.data,
        "alpha": (alpha.value, alpha.revision),
        "beta": (beta.value, beta.revision),
        "filter": consumer.config.filter_subject,
        "names": names,
    }


async def _delete(url: str, stream: str, sequence: int) -> None:
    client = await nats.connect(url)
    await client.jetstream().delete_msg(stream, sequence)
    await client.close()


async def _drop_consumer(url: str, stream: str, durable: str) -> None:
    client = await nats.connect(url)
    await client.jetstream().delete_consumer(stream, durable)
    await client.close()


def _manifest(store: archive.ObjectStore, set_id: str) -> dict:
    return json.loads(store.get(set_id))


def _records(store: archive.ObjectStore, entry: dict) -> list[dict]:
    return [record for digest in entry["chunks"] for record in json.loads(store.get(digest))]


@pytest.mark.feature("jetstream-backup-restore")
def test_owned_names_cover_agentihooks_streams_and_kv_buckets_only() -> None:
    assert backup_jetstream.owned("AGENTIHOOKS-EVENTS")
    assert backup_jetstream.owned("AGENTIHOOKS_DEAD")
    assert backup_jetstream.owned("KV_inbox")
    assert not backup_jetstream.owned(FOREIGN)
    assert not backup_jetstream.owned("XAGENTIHOOKS-EVENTS")


@pytest.mark.feature("jetstream-backup-restore")
def test_canonical_headers_drop_publish_expectations_and_keep_the_message_id() -> None:
    headers = {"Nats-Msg-Id": "event-1", "Nats-Expected-Last-Subject-Sequence": "4", "KV-Operation": "DEL"}
    assert backup_jetstream.canonical(headers) == {"Nats-Msg-Id": "event-1", "KV-Operation": "DEL"}


@pytest.mark.feature("jetstream-backup-restore")
def test_capture_records_every_owned_stream_and_bucket_with_counts(source: str, store: archive.ObjectStore) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    manifest = _manifest(store, set_id)
    events = manifest["streams"][EVENTS]
    records = _records(store, events)
    assert (manifest["format"], manifest["part"], manifest["captured_at"]) == ("1.0", "jetstream", NOW)
    assert sorted(manifest["streams"]) == [EVENTS, STATE]
    assert (events["first_seq"], events["last_seq"], events["messages"]) == (2, 7, 4)
    assert events["config"]["subjects"] == ["drill.>"]
    assert [consumer["durable_name"] for consumer in events["consumers"]] == [READER]
    assert [record["seq"] for record in records] == [2, 4, 5, 6]
    assert [record["headers"]["Nats-Msg-Id"] for record in records] == ["event-2", "event-4", "event-5", "event-6"]
    assert base64.b64decode(records[0]["data"]) == b"event 2"
    assert records[0]["subject"] == "drill.event.2"
    assert manifest["buckets"] == {BUCKET: {"stream": STATE, "keys": 2, "last_revision": 6}}
    assert manifest["streams"][STATE]["keys"] == 2


@pytest.mark.feature("jetstream-backup-restore")
def test_capture_splits_a_stream_into_bounded_chunks(
    source: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_jetstream, "CHUNK", 3)
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    events = _manifest(store, set_id)["streams"][EVENTS]
    assert [len(json.loads(store.get(digest))) for digest in events["chunks"]] == [3, 1]


@pytest.mark.feature("jetstream-backup-restore")
def test_restore_into_an_empty_server_keeps_sequences_headers_and_revisions(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    report = backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))
    restored = asyncio.run(_restored(target))
    assert report == {"part": "jetstream", "set_id": set_id, "status": backup.VERIFIED, "lost": {}}
    assert restored["events"] == (2, 7, 4)
    assert (restored["header"], restored["data"]) == ("event-4", b"event 4")
    assert restored["alpha"] == (b"2", 2)
    assert restored["beta"] == (b"5", 6)
    assert restored["filter"] == "drill.event.>"
    assert restored["names"] == [EVENTS, STATE]


@pytest.mark.feature("jetstream-backup-restore")
def test_restore_fills_gaps_in_bounded_batches(
    source: str, target: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_jetstream, "FILL", 1)
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    report = backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))
    restored = asyncio.run(_restored(target))
    assert report["status"] == backup.VERIFIED
    assert (restored["events"], restored["beta"]) == ((2, 7, 4), (b"5", 6))


@pytest.mark.feature("jetstream-backup-restore")
def test_restore_refuses_a_server_holding_an_agentihooks_stream(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    asyncio.run(_owned_stream(target, "AGENTIHOOKS-STALE", "stale.>"))
    with pytest.raises(backup.Refused, match=backup_jetstream.NOT_EMPTY):
        backup_jetstream.restore(store, set_id, backup_jetstream.Server(target))


@pytest.mark.feature("jetstream-backup-restore")
def test_restore_ignores_streams_it_does_not_own(source: str, target: str, store: archive.ObjectStore) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    asyncio.run(_owned_stream(target, FOREIGN, "foreign.>"))
    assert backup_jetstream.restore(store, set_id, backup_jetstream.Server(target)) == [EVENTS, STATE]
    assert backup_jetstream.verify(store, set_id, backup_jetstream.Server(target))["status"] == backup.VERIFIED


@pytest.mark.feature("jetstream-backup-restore")
def test_forced_restore_replaces_a_stale_owned_stream(source: str, target: str, store: archive.ObjectStore) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    asyncio.run(_owned_stream(target, EVENTS, "drill.>"))
    report = backup_jetstream.drill(store, set_id, backup_jetstream.Server(target), force=True)
    assert report["status"] == backup.VERIFIED
    assert asyncio.run(_restored(target))["events"] == (2, 7, 4)


@pytest.mark.feature("jetstream-backup-restore")
def test_verify_reports_a_planted_missing_message(source: str, target: str, store: archive.ObjectStore) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    backup_jetstream.restore(store, set_id, backup_jetstream.Server(target))
    asyncio.run(_delete(target, EVENTS, 5))
    report = backup_jetstream.verify(store, set_id, backup_jetstream.Server(target))
    assert report == {
        "part": "jetstream",
        "set_id": set_id,
        "status": backup.PARTIAL,
        "lost": {EVENTS: ["digest", "messages"]},
    }


@pytest.mark.feature("jetstream-backup-restore")
def test_verify_reports_a_planted_missing_consumer(source: str, target: str, store: archive.ObjectStore) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    backup_jetstream.restore(store, set_id, backup_jetstream.Server(target))
    asyncio.run(_drop_consumer(target, EVENTS, READER))
    report = backup_jetstream.verify(store, set_id, backup_jetstream.Server(target))
    assert (report["status"], report["lost"]) == (backup.PARTIAL, {EVENTS: ["consumers"]})


@pytest.mark.feature("jetstream-backup-restore")
def test_verify_fails_when_no_stream_matches(source: str, target: str, store: archive.ObjectStore) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    report = backup_jetstream.verify(store, set_id, backup_jetstream.Server(target))
    assert report["status"] == backup.FAILED
    assert sorted(report["lost"]) == [EVENTS, STATE]
    assert report["lost"][EVENTS] == ["consumers", "digest", "first_seq", "last_seq", "messages"]


@pytest.mark.feature("jetstream-backup-restore")
def test_drill_fails_when_a_captured_chunk_is_missing(source: str, target: str, store: archive.ObjectStore) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    chunk = _manifest(store, set_id)["streams"][EVENTS]["chunks"][0]
    (store.root / chunk[:2] / chunk).unlink()
    report = backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))
    assert report == {"part": "jetstream", "set_id": set_id, "status": backup.FAILED, "error": archive.MISSING}
