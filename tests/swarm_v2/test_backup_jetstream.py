"""The JetStream part of the swarm backup against real nats servers: capture, restore, verify and planted faults."""

import asyncio
import base64
import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import nats
import pytest
from nats.errors import TimeoutError as NatsTimeout
from nats.js import JetStreamContext, api
from nats.js.errors import NotFoundError

from hooks.memory import archive
from scripts.events import nats_batch, nats_replicas
from scripts.events.config import REPLICAS_ENV, BusConfig
from scripts.events.factory import open_bus
from scripts.events.subjects import stream_name
from scripts.inbox.bus import Message, SeatInbox
from scripts.swarm_v2 import backup, backup_jetstream
from tests.events import nats_server

pytestmark = pytest.mark.unit

EVENTS = "AGENTIHOOKS-DRILL"
BUCKET = "drill-state"
STATE = f"KV_{BUCKET}"
FOREIGN = "FOREIGN"
LIMITED = "AGENTIHOOKS-LIMITED"
INTEREST = "AGENTIHOOKS-INTEREST"
REPEATED = "AGENTIHOOKS-REPEATED"
SEAT = "eng-1@rig"
READER = "drill-reader"
NOW = 1796400000.0
PAGE = 256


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
    await js.update_stream(replace((await js.stream_info(EVENTS)).config, deny_purge=True))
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


async def _crowd(url: str) -> None:
    client = await nats.connect(url)
    js = client.jetstream()
    for index in range(PAGE):
        await js.add_stream(name=f"{FOREIGN}-{index:03}", subjects=[f"crowd.{index}"], storage=api.StorageType.MEMORY)
        await js.add_consumer(EVENTS, api.ConsumerConfig(durable_name=f"page-{index:03}"))
    await client.close()


async def _limited(url: str) -> None:
    client = await nats.connect(url)
    js = client.jetstream()
    await js.add_stream(name=LIMITED, subjects=["limited.>"], max_msgs=2)
    for index in (1, 2):
        await js.publish(f"limited.{index}", f"limited {index}".encode())
    await js.delete_msg(LIMITED, 2)
    await js.publish("limited.3", b"limited 3")
    info = await js.stream_info(LIMITED)
    await js.update_stream(replace(info.config, max_bytes=info.state.bytes))
    await client.close()


async def _limits(url: str) -> tuple[int | None, int | None, int]:
    client = await nats.connect(url)
    info = await client.jetstream().stream_info(LIMITED)
    await client.close()
    return info.config.max_msgs, info.config.max_bytes, info.state.messages


async def _interest(url: str) -> None:
    client = await nats.connect(url)
    js = client.jetstream()
    await js.add_stream(name=INTEREST, subjects=["interest.>"], retention=api.RetentionPolicy.INTEREST)
    await js.add_consumer(
        INTEREST, api.ConsumerConfig(durable_name="interest-reader", ack_policy=api.AckPolicy.EXPLICIT)
    )
    for index in (1, 2):
        await js.publish(f"interest.{index}", f"interest {index}".encode())
    await client.close()


async def _provisioned(url: str) -> int:
    client = await nats.connect(url)
    info = await nats_replicas.create(
        client.jetstream(), 1, EVENTS, api.StreamConfig(subjects=["drill.>"], deny_purge=True)
    )
    await client.close()
    return info.state.messages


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


async def _renamed_consumer(url: str) -> None:
    client = await nats.connect(url)
    await client.jetstream().add_consumer(EVENTS, api.ConsumerConfig(durable_name=f"{READER}-impostor"))
    await client.close()


def _manifest(store: archive.ObjectStore, set_id: str) -> dict:
    return json.loads(store.get(set_id))


def _records(store: archive.ObjectStore, entry: dict) -> list[dict]:
    return [record for digest in entry["chunks"] for record in json.loads(store.get(digest))]


def _digest(records: list[dict]) -> str:
    lines = [{**record, "headers": backup_jetstream.canonical(record["headers"])} for record in records]
    text = "".join(json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n" for line in lines)
    return hashlib.sha256(text.encode()).hexdigest()


def _planted(store: archive.ObjectStore, set_id: str, change: Callable[[list[dict]], list[dict]]) -> str:
    manifest = _manifest(store, set_id)
    entry = manifest["streams"][EVENTS]
    entry["chunks"] = [store.put(json.dumps(change(_records(store, entry))).encode())]
    return store.put(json.dumps(manifest).encode())


async def _replicas(url: str) -> dict[str, int | None]:
    client = await nats.connect(url)
    infos = await client.jetstream().streams_info()
    await client.close()
    return {info.config.name or "": info.config.num_replicas for info in infos}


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
def test_a_session_connects_once_to_its_server_with_its_credentials(
    store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    async def refused(url: str, **options: object) -> None:
        seen.update(url=url, **options)
        raise ConnectionRefusedError(url)

    monkeypatch.setattr(backup_jetstream, "auth_options", lambda credentials: {"user_credentials": credentials})
    monkeypatch.setattr(nats, "connect", refused)
    with pytest.raises(ConnectionRefusedError):
        backup_jetstream.capture(backup_jetstream.Server("nats://backup.invalid:4222", "drill-creds"), store, NOW)
    assert seen == {
        "url": "nats://backup.invalid:4222",
        "allow_reconnect": False,
        "name": backup_jetstream.connection_name(),
        "user_credentials": "drill-creds",
    }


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
    assert events["digest"] == _digest(records)
    assert manifest["buckets"] == {BUCKET: {"stream": STATE, "keys": 2, "last_revision": 6}}
    assert manifest["streams"][STATE]["keys"] == 2
    payloads = {record["subject"]: record["data"] for record in _records(store, manifest["streams"][STATE])}
    assert payloads[f"$KV.{BUCKET}.gamma"] == ""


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
    with pytest.raises(backup.Refused, match=backup_jetstream.NOT_EMPTY):
        backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))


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


@pytest.mark.feature("bus-backup-off-workstation")
def test_capture_by_name_takes_the_named_streams_alone_and_no_consumer(
    source: str, target: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_jetstream, "CHUNK", 3)
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])
    entry = _manifest(store, set_id)["streams"]
    assert list(entry) == [EVENTS]
    assert (entry[EVENTS]["first_seq"], entry[EVENTS]["last_seq"], entry[EVENTS]["messages"]) == (2, 7, 4)
    assert (entry[EVENTS]["consumers"], len(entry[EVENTS]["chunks"])) == ([], 2)
    assert backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))["status"] == backup.VERIFIED


@pytest.mark.feature("bus-backup-off-workstation")
def test_capture_by_name_refuses_a_stream_the_server_does_not_hold(source: str, store: archive.ObjectStore) -> None:
    with pytest.raises(backup.Refused, match="there is no stream KV_gone"):
        backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [STATE, "KV_gone"])


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_record_rewritten_during_the_copy_is_kept_once_as_its_newest(
    source: str, target: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = JetStreamContext.get_msg
    calls = 0

    async def rewriting(js: JetStreamContext, stream: str, **request: Any) -> api.RawStreamMsg:
        nonlocal calls
        calls += 1
        if calls == 1:
            await js.publish(f"$KV.{BUCKET}.alpha", b"newest")
        return await read(js, stream, **request)

    monkeypatch.setattr(JetStreamContext, "get_msg", rewriting)
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [STATE])
    monkeypatch.undo()
    entry = _manifest(store, set_id)["streams"][STATE]
    alpha = [record for record in _records(store, entry) if record["subject"] == f"$KV.{BUCKET}.alpha"]
    assert [base64.b64decode(record["data"]) for record in alpha] == [b"newest"]
    assert backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))["status"] == backup.VERIFIED


@pytest.mark.feature("bus-backup-off-workstation")
def test_an_emptied_stream_is_copied_and_restored_empty(source: str, target: str, store: archive.ObjectStore) -> None:
    for sequence in (2, 4, 5, 6):
        asyncio.run(_delete(source, EVENTS, sequence))
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])
    assert _manifest(store, set_id)["streams"][EVENTS]["messages"] == 0
    assert backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))["status"] == backup.VERIFIED


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_stream_written_faster_than_it_is_read_is_refused(
    source: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_jetstream, "MORE", -1)
    with pytest.raises(backup.Refused, match=f"{EVENTS} never stood still"):
        backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_stream_made_anew_during_the_copy_is_refused(
    source: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = JetStreamContext.get_msg
    calls = 0

    async def remaking(js: JetStreamContext, stream: str, **request: Any) -> api.RawStreamMsg:
        nonlocal calls
        calls += 1
        if calls == 1:
            await js.delete_stream(EVENTS)
            await js.add_stream(name=EVENTS, subjects=["drill.>"])
        return await read(js, stream, **request)

    monkeypatch.setattr(JetStreamContext, "get_msg", remaking)
    with pytest.raises(backup.Refused, match=f"{EVENTS} went back while it was copied"):
        backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_read_the_server_answers_too_late_is_asked_again(
    source: str, target: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = JetStreamContext.get_msg
    calls = 0

    async def slow(js: JetStreamContext, stream: str, **request: Any) -> api.RawStreamMsg:
        nonlocal calls
        calls += 1
        if calls % 2:
            raise NatsTimeout
        return await read(js, stream, **request)

    monkeypatch.setattr(JetStreamContext, "get_msg", slow)
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])
    assert _manifest(store, set_id)["streams"][EVENTS]["messages"] == 4
    assert backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))["status"] == backup.VERIFIED


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_server_that_never_answers_a_read_ends_the_copy(
    source: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    async def silent(*_: object, **__: object) -> None:
        nonlocal calls
        calls += 1
        raise NatsTimeout

    monkeypatch.setattr(JetStreamContext, "get_msg", silent)
    with pytest.raises(TimeoutError):
        backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])
    assert calls == backup_jetstream.TRIES


def _counted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The streams single messages are asked of, one entry for each request."""
    read = JetStreamContext.get_msg
    asked: list[str] = []

    async def counting(js: JetStreamContext, stream: str, **request: Any) -> api.RawStreamMsg:
        asked.append(stream)
        return await read(js, stream, **request)

    monkeypatch.setattr(JetStreamContext, "get_msg", counting)
    return asked


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_copy_and_its_comparison_ask_for_one_message_alone_only_at_the_end_of_the_stream(
    source: str, target: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _counted(monkeypatch)
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])
    assert asked == [EVENTS]
    assert backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))["status"] == backup.VERIFIED
    assert asked == [EVENTS]


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_login_that_may_make_no_reader_copies_one_message_at_a_time(
    source: str, target: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS, STATE])
    asked = _counted(monkeypatch)
    with monkeypatch.context() as login:
        login.setattr(nats_batch, "may_stream", lambda *_: False)
        set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS, STATE])
    assert asked == [EVENTS] * 5 + [STATE] * 4
    assert set_id == whole
    assert backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))["status"] == backup.VERIFIED


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.parametrize(
    ("silent", "given", "singles"),
    [(1, 5, 1), (backup_jetstream.TRIES, 2 + backup_jetstream.TRIES, 3)],
    ids=["once", "for good"],
)
def test_a_reader_that_falls_silent_is_made_again_after_its_last_message(
    source: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch, silent: int, given: int, singles: int
) -> None:
    whole = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])
    read = nats_batch._numbered  # pyright: ignore[reportPrivateUsage]
    calls = 0

    async def stopping(*args: Any) -> Any:
        nonlocal calls
        calls += 1
        if 3 <= calls < 3 + silent:
            raise NatsTimeout
        return await read(*args)

    monkeypatch.setattr(nats_batch, "_numbered", stopping)
    asked = _counted(monkeypatch)
    assert backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS]) == whole
    assert (calls, len(asked)) == (given, singles)


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_record_rewritten_while_the_reader_sends_is_kept_once_as_its_newest(
    source: str, target: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = nats_batch._numbered  # pyright: ignore[reportPrivateUsage]
    calls = 0

    async def rewriting(js: JetStreamContext, *args: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            await js.publish(f"$KV.{BUCKET}.alpha", b"newest")
        return await read(js, *args)

    monkeypatch.setattr(nats_batch, "_numbered", rewriting)
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [STATE])
    monkeypatch.undo()
    records = _records(store, _manifest(store, set_id)["streams"][STATE])
    assert [record["seq"] for record in records] == [5, 6, 7]
    assert base64.b64decode(records[-1]["data"]) == b"newest"
    assert backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))["status"] == backup.VERIFIED


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_part_of_a_copy_ends_when_its_data_is_large_enough(
    source: str, target: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_jetstream, "CHUNK_BYTES", 13)
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])
    chunks = _manifest(store, set_id)["streams"][EVENTS]["chunks"]
    assert [len(json.loads(store.get(digest))) for digest in chunks] == [2, 2]
    assert backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))["status"] == backup.VERIFIED


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.parametrize("given", [0, 2])
def test_a_reader_that_ends_early_fails_the_copy_with_both_counts(
    source: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch, given: int
) -> None:
    read = nats_batch._numbered  # pyright: ignore[reportPrivateUsage]
    calls = 0

    async def ending(*args: Any) -> Any:
        nonlocal calls
        calls += 1
        return await read(*args) if calls <= given else None

    async def nothing_left(*_: object, **__: object) -> None:
        raise NotFoundError

    monkeypatch.setattr(nats_batch, "_numbered", ending)
    monkeypatch.setattr(JetStreamContext, "get_msg", nothing_left)
    with pytest.raises(backup.Refused, match=f"^{EVENTS}: the copy holds {given} messages and the stream 4$"):
        backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])


async def _grown(js: JetStreamContext) -> None:
    for index in (8, 9):
        await js.publish(f"drill.event.{index}", b"written after the read")


async def _ended(js: JetStreamContext) -> None:
    for sequence in (2, 5):
        await js.delete_msg(EVENTS, sequence)


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.parametrize(("change", "held", "ended"), [(_grown, 4, 0), (_ended, 2, 2)], ids=["grown", "ended"])
def test_what_changes_after_the_read_is_counted_apart_and_fails_no_copy(
    source: str,
    store: archive.ObjectStore,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[JetStreamContext], Awaitable[None]],
    held: int,
    ended: int,
) -> None:
    ask = JetStreamContext.stream_info
    calls = 0
    told: list[str] = []

    async def changing(js: JetStreamContext, name: str) -> api.StreamInfo:
        nonlocal calls
        calls += 1
        if calls == 2:
            await change(js)
        return await ask(js, name)

    monkeypatch.setattr(JetStreamContext, "stream_info", changing)
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS], told.append)
    assert _manifest(store, set_id)["streams"][EVENTS]["messages"] == 4
    assert told[-1] == f"counted {EVENTS}: 4 messages stored, the stream holds {held} of them and {ended} ended since"
    assert calls == 2


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_stream_that_still_counts_a_message_that_went_is_asked_once_more(
    source: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = JetStreamContext.stream_info
    answers: list[api.StreamInfo] = []

    async def lagging(js: JetStreamContext, name: str) -> api.StreamInfo:
        before_the_read, right_after_it = not answers, len(answers) == 1
        answer = answers[0] if right_after_it else await ask(js, name)
        answers.append(answer)
        if before_the_read:
            await js.delete_msg(EVENTS, 4)
        return answer

    monkeypatch.setattr(JetStreamContext, "stream_info", lagging)
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])
    assert _manifest(store, set_id)["streams"][EVENTS]["messages"] == 3
    assert len(answers) == 3


async def _repeated(url: str) -> None:
    client = await nats.connect(url)
    js = client.jetstream()
    await js.add_stream(name=REPEATED, subjects=["repeated.>"], duplicate_window=0.1)
    for index in range(3):
        await js.publish(f"repeated.{index}", b"again", headers={"Nats-Msg-Id": "one"})
        await asyncio.sleep(0.3)
    await js.update_stream(replace((await js.stream_info(REPEATED)).config, duplicate_window=120.0))
    await client.close()


async def _window(url: str) -> float | None:
    client = await nats.connect(url)
    info = await client.jetstream().stream_info(REPEATED)
    await client.close()
    return info.config.duplicate_window


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_message_id_that_came_again_after_its_window_is_restored_each_time(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    asyncio.run(_repeated(source))
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [REPEATED])
    assert _manifest(store, set_id)["streams"][REPEATED]["messages"] == 3
    report = backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))
    assert (report["status"], report["lost"]) == (backup.VERIFIED, {})
    assert asyncio.run(_window(target)) == 120.0


async def _many_repeated(url: str) -> None:
    client = await nats.connect(url)
    try:
        js = client.jetstream()
        await js.add_stream(
            name=REPEATED,
            subjects=["repeated.>"],
            first_seq=17,
            duplicate_window=0,
            sources=[api.StreamSource(name="ABSENT_REPEAT_SEED", filter_subject="absent.repeat.seed")],
        )
        for index in range(12_002):
            ack = await js.publish(
                f"repeated.{index}",
                f"saved content {index}".encode(),
                headers={"Nats-Msg-Id": f"again-{index % 7}", "Saved-Index": str(index)},
            )
            assert ack.seq == index + 17 and not ack.duplicate
        await js.delete_msg(REPEATED, 54)
        await js.delete_msg(REPEATED, 12_018)
        config = (await js.stream_info(REPEATED)).config
        await js.update_stream(replace(config, sources=None, duplicate_window=120.0))
    finally:
        await client.close()


async def _restore_before_minute(store: archive.ObjectStore, set_id: str, url: str) -> list[str]:
    server = backup_jetstream.Server(url)
    return await asyncio.wait_for(
        backup_jetstream._session(
            server, lambda bus: backup_jetstream._restore(bus, store, set_id, False, server, lambda _: None)
        ),
        timeout=55,
    )


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.timeout(90)
def test_twelve_thousand_repeated_ids_restore_under_a_minute_with_every_saved_record(
    source: str, target: str, store: archive.ObjectStore, record_property: Callable[[str, object], None]
) -> None:
    asyncio.run(_many_repeated(source))
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [REPEATED])
    saved = _manifest(store, set_id)["streams"][REPEATED]
    records = _records(store, saved)
    assert len(records) == 12_000
    assert {record["headers"]["Nats-Msg-Id"] for record in records} == {f"again-{index}" for index in range(7)}
    started = time.monotonic()
    try:
        assert asyncio.run(_restore_before_minute(store, set_id, target)) == [REPEATED]
    finally:
        seconds = time.monotonic() - started
        record_property("restore_seconds", seconds)
        print(f"REPEATED_ID_RESTORE messages=12000 seconds={seconds:.3f}", flush=True)
    assert seconds < 60
    restored_id = backup_jetstream.capture(backup_jetstream.Server(target), store, NOW, [REPEATED])
    restored = _manifest(store, restored_id)["streams"][REPEATED]
    assert _records(store, restored) == records
    assert (restored["first_seq"], restored["last_seq"], restored["messages"]) == (
        saved["first_seq"],
        saved["last_seq"],
        saved["messages"],
    )
    assert restored["config"] == saved["config"]
    assert backup_jetstream.verify(store, set_id, backup_jetstream.Server(target))["status"] == backup.VERIFIED


@pytest.mark.feature("bus-backup-off-workstation")
def test_restore_refuses_a_server_that_keeps_duplicate_detection_enabled(
    source: str, target: str, store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    asyncio.run(_repeated(source))
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [REPEATED])
    created = backup_jetstream._created

    async def normalized(js: JetStreamContext, stream: api.StreamConfig, replicas: int, copies: int) -> api.StreamInfo:
        info = await created(js, stream, replicas, copies)
        return replace(info, config=replace(info.config, duplicate_window=120.0))

    monkeypatch.setattr(backup_jetstream, "_created", normalized)
    with pytest.raises(backup.Refused, match=f"{REPEATED}.*duplicate"):
        backup_jetstream.restore(store, set_id, backup_jetstream.Server(target))
    empty_id = backup_jetstream.capture(backup_jetstream.Server(target), store, NOW, [REPEATED])
    assert _manifest(store, empty_id)["streams"][REPEATED]["messages"] == 0


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_restored_inbox_delivers_no_message_again_that_was_taken_before_the_copy(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    taken, waiting = Message("taken", "sender", "done"), Message("waiting", "sender", "still open")
    live = open_bus(BusConfig(backend="nats", url=source, scoped=True))
    try:
        mail = SeatInbox(live, "rig")
        reader = mail.consumer(SEAT, "old")
        mail.send(SEAT, taken)
        assert [reader.confirm(receipt) for receipt in reader.fetch(1, 1000)] == [True]
        mail.send(SEAT, waiting)
    finally:
        live.close()
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [stream_name("rig", "STATE_inbox")])
    assert backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))["status"] == backup.VERIFIED
    restored = open_bus(BusConfig(backend="nats", url=target, scoped=True))
    try:
        mail = SeatInbox(restored, "rig")
        reader = mail.consumer(SEAT, "new")
        assert reader.fetch(2, 300) == []
        for message in (taken, waiting):
            mail.send(SEAT, message)
        assert [receipt.event.id for receipt in reader.fetch(2, 1000)] == ["waiting"]
    finally:
        restored.close()


@pytest.mark.feature("bus-backup-off-workstation")
def test_each_step_is_told_with_its_stream_before_it_starts(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    told: list[str] = []
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS], told.append)
    counted = f"counted {EVENTS}: 4 messages stored, the stream holds 4 of them and 0 ended since"
    assert told == [f"reading {EVENTS}", f"storing 4 messages of {EVENTS}", counted]
    told.clear()
    backup_jetstream.drill(store, set_id, backup_jetstream.Server(target), tell=told.append)
    assert told == [f"restoring {EVENTS}", f"comparing {EVENTS}"]


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_session_answers_on_the_inbox_its_login_may_hear(
    store: archive.ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    async def refused(url: str, **options: object) -> None:
        seen.update(options)
        raise ConnectionRefusedError(url)

    monkeypatch.setattr(backup_jetstream, "auth_options", lambda credentials: {"inbox_prefix": "_INBOX.own"})
    monkeypatch.setattr(nats, "connect", refused)
    with pytest.raises(ConnectionRefusedError):
        backup_jetstream.capture(
            backup_jetstream.Server("nats://backup.invalid:4222", inbox="_INBOX_BACKUP"), store, NOW
        )
    assert seen["inbox_prefix"] == "_INBOX_BACKUP"


@pytest.mark.feature("jetstream-backup-restore")
def test_verify_reports_a_planted_missing_consumer(source: str, target: str, store: archive.ObjectStore) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    backup_jetstream.restore(store, set_id, backup_jetstream.Server(target))
    asyncio.run(_drop_consumer(target, EVENTS, READER))
    report = backup_jetstream.verify(store, set_id, backup_jetstream.Server(target))
    assert (report["status"], report["lost"]) == (backup.PARTIAL, {EVENTS: ["consumers"]})


@pytest.mark.feature("jetstream-backup-restore")
def test_verify_reports_a_planted_consumer_under_another_name(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    backup_jetstream.restore(store, set_id, backup_jetstream.Server(target))
    asyncio.run(_drop_consumer(target, EVENTS, READER))
    asyncio.run(_renamed_consumer(target))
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


@pytest.mark.feature("jetstream-backup-restore")
def test_capture_reads_listings_longer_than_one_server_page(source: str, store: archive.ObjectStore) -> None:
    asyncio.run(_crowd(source))
    manifest = _manifest(store, backup_jetstream.capture(backup_jetstream.Server(source), store, NOW))
    assert sorted(manifest["streams"]) == [EVENTS, STATE]
    names = [consumer["durable_name"] for consumer in manifest["streams"][EVENTS]["consumers"]]
    assert names == [READER, *(f"page-{index:03}" for index in range(PAGE))]


@pytest.mark.feature("jetstream-backup-restore")
def test_drill_fails_when_a_record_would_land_on_another_sequence(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    planted = _planted(store, set_id, lambda records: records[::-1])
    report = backup_jetstream.drill(store, planted, backup_jetstream.Server(target))
    assert report == {
        "part": "jetstream",
        "set_id": planted,
        "status": backup.FAILED,
        "error": backup_jetstream.SHIFTED,
    }


@pytest.mark.feature("bus-backup-off-workstation")
def test_drill_names_the_reason_when_the_server_refuses_a_message(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    def ending(records: list[dict]) -> list[dict]:
        return [{**record, "headers": {**record["headers"], "Nats-TTL": "5s"}} for record in records]

    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW, [EVENTS])
    report = backup_jetstream.drill(store, _planted(store, set_id, ending), backup_jetstream.Server(target))
    assert report["status"] == backup.FAILED
    assert "TTL" in report["error"]


@pytest.mark.feature("jetstream-backup-restore")
def test_drill_reports_a_chunk_missing_the_first_message_as_partial(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    planted = _planted(store, set_id, lambda records: records[1:])
    report = backup_jetstream.drill(store, planted, backup_jetstream.Server(target))
    assert (report["status"], report["lost"]) == (backup.PARTIAL, {EVENTS: ["digest", "first_seq", "messages"]})


@pytest.mark.feature("jetstream-backup-restore")
def test_restore_creates_every_stream_at_the_bus_replica_count(
    source: str, store: archive.ObjectStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    monkeypatch.setenv(REPLICAS_ENV, "3")
    with nats_server.cluster(tmp_path / "cluster") as urls:
        report = backup_jetstream.drill(store, set_id, backup_jetstream.Server(urls[0]))
        replicas = asyncio.run(_replicas(urls[0]))
    assert report["status"] == backup.VERIFIED
    assert replicas == {EVENTS: 3, STATE: 3}


@pytest.mark.feature("jetstream-backup-restore")
def test_the_bus_provisions_a_restored_stream_again_as_it_does_on_the_source(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    backup_jetstream.restore(store, set_id, backup_jetstream.Server(target))
    assert asyncio.run(_provisioned(source)) == 4
    assert asyncio.run(_provisioned(target)) == 4


@pytest.mark.feature("jetstream-backup-restore")
def test_restore_keeps_a_sparse_stream_held_at_its_message_and_byte_limits(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    asyncio.run(_limited(source))
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    report = backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))
    assert (report["status"], report["lost"]) == (backup.VERIFIED, {})
    assert asyncio.run(_limits(target)) == asyncio.run(_limits(source))


@pytest.mark.feature("jetstream-backup-restore")
def test_restore_keeps_the_unacknowledged_messages_of_an_interest_stream(
    source: str, target: str, store: archive.ObjectStore
) -> None:
    asyncio.run(_interest(source))
    set_id = backup_jetstream.capture(backup_jetstream.Server(source), store, NOW)
    report = backup_jetstream.drill(store, set_id, backup_jetstream.Server(target))
    assert (report["status"], report["lost"]) == (backup.VERIFIED, {})
