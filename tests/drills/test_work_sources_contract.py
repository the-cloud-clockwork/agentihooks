import asyncio
import hashlib
import json
from copy import deepcopy
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from nats.js.errors import NotFoundError

from scripts.drills import work_sources
from scripts.drills.work_compare import compare_snapshots
from scripts.drills.work_sources import (
    bucket,
    bus_sources,
    execution_work,
    inbox_work,
    inventory,
    messages,
    publication_work,
    redis_tasks,
    settle_exited,
    state_fields,
    state_work,
    work,
)
from scripts.events import nats_batch
from scripts.events.config import SCOPED_STATE_BUCKETS
from scripts.events.nats_state import IMPORT_PENDING, REVISION, REVISION_BASE
from scripts.events.subjects import stream_name, subject
from scripts.hive import presence
from scripts.inbox.store import PREFIX as INBOX
from scripts.swarm.store import PREFIX
from tests.drills.test_work_compare_contract import saved


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


def expected_work(kind: str, key: str, fields: dict[str, Any], swarm: str = "drill") -> dict[str, Any]:
    return {
        "id": json.dumps([swarm, kind, key], separators=(",", ":")),
        "kind": kind,
        "swarm": swarm,
        "key": key,
        **fields,
    }


def event(kind: str = "execution.started", task: bool = True, hive: bool = True) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": "engineer-one",
        "state": "ignored",
        "owner": "ignored",
        "generation": 3,
        "input_prompt": "private",
    }
    if task:
        data["task"] = "task-one"
    if hive:
        data["hive"] = "hive-one"
    return {
        "id": "event-one",
        "type": kind,
        "swarm": "drill",
        "key": "execution-one",
        "version": 2,
        "author": "hive-author",
        "cause": "offer-one",
        "data": data,
    }


@pytest.mark.feature("drill-work-ledger")
def test_work_identity_keeps_scope_kind_key_and_fields() -> None:
    fields = {"state": "working", "owner": "one", "generation": 3}
    assert work("spoke-work", "drill", "key.with:punctuation", fields) == expected_work(
        "spoke-work", "key.with:punctuation", fields
    )


@pytest.mark.feature("drill-work-ledger")
def test_inventory_pages_are_complete_and_stalled_pages_fail() -> None:
    first, second = SimpleNamespace(config=SimpleNamespace(name="a")), SimpleNamespace(config=SimpleNamespace(name="b"))
    pages = [MagicMock(streams=[first], total=2), MagicMock(streams=[second], total=2)]
    for page in pages:
        page.__iter__.return_value = iter(page.streams)
    js = SimpleNamespace(streams_info_iterator=AsyncMock(side_effect=pages))
    assert asyncio.run(inventory(js)) == {"a": first, "b": second}
    assert js.streams_info_iterator.await_args_list == [call(offset=0), call(offset=1)]
    empty = MagicMock(streams=[], total=1)
    empty.__iter__.return_value = iter([])
    js = SimpleNamespace(streams_info_iterator=AsyncMock(side_effect=[empty]))
    with pytest.raises(RuntimeError, match="^NATS stream inventory did not advance$"):
        asyncio.run(inventory(js))


@pytest.mark.feature("drill-work-ledger")
def test_message_reads_include_last_sequence_skip_holes_and_refuse_changed_counts() -> None:
    info = SimpleNamespace(
        config=SimpleNamespace(name="stream-one"), state=SimpleNamespace(first_seq=0, last_seq=3, messages=2)
    )

    async def read(name: str, sequence: int) -> int:
        assert name == "stream-one"
        if sequence == 2:
            raise NotFoundError
        return sequence

    js = SimpleNamespace(get_msg=AsyncMock(side_effect=read))
    assert asyncio.run(messages(js, info)) == [1, 3]
    assert js.get_msg.await_args_list == [call("stream-one", 1), call("stream-one", 2), call("stream-one", 3)]
    info.state.messages = 3
    with pytest.raises(RuntimeError, match="^NATS stream changed during capture: stream-one$"):
        asyncio.run(messages(js, info))


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("metadata", [None, {}, {REVISION_BASE: "100"}])
def test_bucket_keeps_latest_values_revision_fences_and_chunk_reads(metadata: dict[str, str] | None) -> None:
    prefix = subject("drill", "state", "spoke-work") + "."
    info = SimpleNamespace(config=SimpleNamespace(name="state-one", metadata=metadata))
    held = {
        prefix + "one": nats_batch.Last(b"new", {}, 2),
        prefix + "explicit": nats_batch.Last(b"reference", {REVISION: "77"}, 3),
        prefix + "removed": nats_batch.Last(b"", {"KV-Operation": "DEL"}, 4),
        prefix + "purged": nats_batch.Last(b"", {"KV-Operation": "PURGE"}, 5),
        prefix + "_chunks.part": nats_batch.Last(b"chunk-data", {}, 6),
    }

    async def decode(read: Any, value: bytes) -> bytes:
        return await read("_chunks.part") if value == b"reference" else value

    js = object()
    with (
        patch("scripts.drills.work_sources.latest", new=AsyncMock(return_value=held)) as reader,
        patch("scripts.drills.work_sources.nats_payload.decode", new=AsyncMock(side_effect=decode)),
    ):
        result = asyncio.run(bucket(js, info, "drill", "spoke-work"))
    reader.assert_awaited_once_with(js, "state-one")
    assert result == {
        "one": {"revision": 102 if metadata else 2, "value": b"new"},
        "explicit": {"revision": 77, "value": b"chunk-data"},
    }


@pytest.mark.feature("drill-work-ledger")
def test_bucket_refuses_imports_and_unexpected_subjects() -> None:
    info = SimpleNamespace(config=SimpleNamespace(name="state-one", metadata={IMPORT_PENDING: "yes"}))
    with pytest.raises(RuntimeError, match="^scoped state migration is incomplete$"):
        asyncio.run(bucket(object(), info, "drill", "spoke-work"))
    info.config.metadata = {}
    held = {"foreign.subject": nats_batch.Last(b"{}", {}, 1)}
    with patch("scripts.drills.work_sources.latest", new=AsyncMock(return_value=held)):
        with pytest.raises(ValueError, match="^unexpected state subject in state-one$"):
            asyncio.run(bucket(object(), info, "drill", "spoke-work"))


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("stored", [nats_batch.Last(b"late page", {}, 9), None])
def test_bucket_reads_a_page_written_after_the_listing_and_names_a_missing_one(stored: nats_batch.Last | None) -> None:
    prefix = subject("drill", "state", "spoke-work") + "."
    info = SimpleNamespace(config=SimpleNamespace(name="state-one", metadata={}))

    async def decode(read: Any, value: bytes) -> bytes:
        return await read("_chunks.late")

    js = object()
    with (
        patch.object(
            work_sources, "latest", new=AsyncMock(return_value={prefix + "one": nats_batch.Last(b"x", {}, 1)})
        ),
        patch.object(nats_batch, "one_by_one", new=AsyncMock(return_value=[stored])) as reader,
        patch("scripts.drills.work_sources.nats_payload.decode", new=AsyncMock(side_effect=decode)),
    ):
        if stored is None:
            with pytest.raises(ValueError, match="^state page '_chunks.late' is missing$"):
                asyncio.run(bucket(js, info, "drill", "spoke-work"))
        else:
            assert asyncio.run(bucket(js, info, "drill", "spoke-work")) == {
                "one": {"revision": 1, "value": b"late page"}
            }
    reader.assert_awaited_once_with(js, "state-one", [prefix + "_chunks.late"])


def listing(pages: dict[int, dict[str, Any]]) -> SimpleNamespace:
    async def request(address: str, body: bytes, timeout: float) -> SimpleNamespace:
        assert address == "$JS.API.STREAM.INFO.stream-one"
        asked = json.loads(body)
        assert asked["subjects_filter"] == ">"
        return SimpleNamespace(data=json.dumps(pages[asked["offset"]]).encode())

    return SimpleNamespace(_prefix="$JS.API", _nc=SimpleNamespace(request=request))


@pytest.mark.feature("drill-work-ledger")
def test_subject_listing_joins_overlapping_pages_and_raises_a_server_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(work_sources, "OVERLAP", 1)
    pages = {
        0: {"total": 3, "state": {"last_seq": 7, "subjects": {"a": 1, "b": 2}}},
        1: {"total": 3, "state": {"last_seq": 9, "subjects": {"b": 2, "c": 4}}},
    }
    assert asyncio.run(work_sources.listed(listing(pages), "stream-one", ">")) == ({"a": 1, "b": 2, "c": 4}, 7)
    empty = {0: {"total": 0, "state": {"last_seq": 0}}}
    assert asyncio.run(work_sources.listed(listing(empty), "stream-one", ">")) == ({}, 0)
    refused = {0: {"error": {"code": 404, "err_code": 10059, "description": "stream not found"}}}
    with pytest.raises(NotFoundError):
        asyncio.run(work_sources.listed(listing(refused), "stream-one", ">"))


@pytest.mark.feature("drill-work-ledger")
def test_latest_allows_purged_pages_and_refuses_lost_keys() -> None:
    found = nats_batch.Last(b"value", {}, 1)
    names = {"state.one": 1, "state._chunks.old": 1}
    reads = [[found, None], [None, None], *([[None]] * work_sources.ROUNDS)]
    with (
        patch.object(work_sources, "listed", new=AsyncMock(return_value=(names, 2))),
        patch.object(nats_batch, "one_by_one", new=AsyncMock(side_effect=reads)),
    ):
        assert asyncio.run(work_sources.latest(object(), "state-one")) == {"state.one": found}
        with pytest.raises(RuntimeError, match="^NATS stream lost 1 listed keys during capture: state-one$"):
            asyncio.run(work_sources.latest(object(), "state-one"))


@pytest.mark.feature("drill-work-ledger")
def test_latest_leaves_out_a_key_deleted_during_the_read_and_takes_one_written_again() -> None:
    kept, written = nats_batch.Last(b"value", {}, 1), nats_batch.Last(b"again", {}, 5)
    before = {"state.kept": 1, "state.ended": 1, "state.late": 1, "state.written": 1}
    listings = [(before, 3), ({name: 1 for name in before if name != "state.ended"}, 5), ({"state.kept": 1}, 6)]
    reads = [[kept, None, None, None], [None, None, written], [None]]
    with (
        patch.object(work_sources, "listed", new=AsyncMock(side_effect=listings)),
        patch.object(nats_batch, "one_by_one", new=AsyncMock(side_effect=reads)),
    ):
        assert asyncio.run(work_sources.latest(object(), "state-one")) == {"state.kept": kept, "state.written": written}


@pytest.mark.feature("drill-work-ledger")
def test_filtered_reads_refuse_a_changed_count() -> None:
    js = SimpleNamespace(get_msg=AsyncMock(side_effect=NotFoundError))
    with patch.object(work_sources, "listed", new=AsyncMock(return_value=({"events.one": 1}, 3))):
        with pytest.raises(RuntimeError, match="^NATS stream changed during capture: stream-one$"):
            asyncio.run(work_sources.filtered(js, "stream-one", "events.>"))


@pytest.mark.feature("drill-work-ledger")
def test_plain_state_fields_keep_only_observation_fields_and_tombstones() -> None:
    fields = {
        "task_generation": 4,
        "hive": "h",
        "state": "ready",
        "owner": "o",
        "name": "n",
        "generation": 2,
        "execution": "e",
        "claim_key": "c",
        "claim_revision": 3,
        "task": "t",
        "attempt": 1,
        "expires_ms": 100,
        "heartbeat_ms": 90,
    }
    assert state_fields("spoke-work", json.dumps({**fields, "input_prompt": "private"}).encode()) == (fields, None)
    assert state_fields("hive-executions", b"sent") == ({"state": "sent"}, None)
    assert state_fields("execution-starts", b"null") == ({"state": "reserved"}, None)
    assert state_fields("spoke-pending", b"null") == ({"state": "settled"}, None)
    assert state_fields("spoke-pending", b"{}") == ({"state": "settled"}, None)


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("kind", ["task.offered", "execution.started", "execution.exited"])
@pytest.mark.parametrize("task", [True, False])
@pytest.mark.parametrize("hive", [True, False])
def test_nested_state_preserves_task_and_execution_identity_without_overwriting_state(
    kind: str, task: bool, hive: bool
) -> None:
    raw_event = event(kind, task, hive)
    raw = {"state": "ready", "owner": "original", "generation": 9, "event": raw_event, "input_prompt": "private"}
    expected: dict[str, Any] = {
        "state": "ready",
        "owner": "original",
        "generation": 2,
        "name": "engineer-one",
        "event": "event-one",
        "task": "task-one" if task else "execution-one",
    }
    if hive:
        expected["hive"] = "hive-one"
    if kind.startswith("execution."):
        expected.update(execution="execution-one", owner="hive-one" if hive else "")
    fields, start = state_fields("spoke-work", json.dumps(raw).encode())
    assert fields == expected
    summary = {**raw_event, "data": {key: value for key, value in raw_event["data"].items() if key != "input_prompt"}}
    assert start == (summary if kind == "execution.started" else None)
    direct, direct_start = state_fields("execution-starts", json.dumps(raw_event).encode())
    assert direct == {
        **summary["data"],
        "state": "started",
        "execution": "execution-one",
        "generation": 2,
        "owner": "hive-one" if hive else "",
    }
    assert direct_start == summary


@pytest.mark.feature("drill-work-ledger")
def test_publications_and_started_records_keep_complete_identity() -> None:
    start = event()
    start["data"] = {"name": "engineer-one", "hive": "hive-one", "task": "task-one", "task_generation": 4}
    key = hashlib.sha256(start["id"].encode()).hexdigest()
    sources = {
        "events": [start, {**start, "swarm": "other", "key": "foreign"}],
        "buckets": {"drill": {"hive-executions": {key: {"revision": 7}, "orphan": {"revision": 8}}}},
    }
    assert publication_work(sources) == [
        expected_work(
            "hive-executions",
            key,
            {
                "state": "sent",
                "revision": 7,
                **start["data"],
                "execution": "execution-one",
                "generation": 2,
                "event": "event-one",
            },
        ),
        expected_work("hive-executions", "orphan", {"state": "sent", "revision": 8}),
    ]
    key = json.dumps(["execution-one", 2])
    assert execution_work([start, start]) == [
        expected_work(
            "execution", key, {**start["data"], "state": "started", "execution": "execution-one", "generation": 2}
        )
    ]


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize(
    "change", [{}, {"swarm": "other"}, {"key": "unmatched"}, {"version": 4}, {"type": "execution.started"}]
)
def test_exit_settlement_changes_only_the_matching_execution(change: dict[str, Any]) -> None:
    records = [
        expected_work("execution", "one", {"execution": "execution-one", "generation": 2, "state": "started"}),
        expected_work("execution", "two", {"execution": "other", "generation": 2, "state": "started"}),
        expected_work("execution", "three", {"execution": "execution-one", "generation": 3, "state": "started"}),
    ]
    expected = deepcopy(records)
    if not change:
        expected[0]["state"] = "settled"
    settle_exited(records, [{**event("execution.exited"), **change}])
    assert records == expected


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("now", [0, 100])
def test_state_summary_keeps_bucket_revisions_presence_boundaries_and_work(now: int) -> None:
    buckets: dict[str, Any] = {name: {} for name in SCOPED_STATE_BUCKETS}
    buckets["spoke-work"]["work-one"] = {
        "revision": 7,
        "value": b'{"state":"ready","owner":"one","input_prompt":"private"}',
    }
    buckets[presence.BUCKET] = {
        "expired": {"revision": 8, "value": json.dumps({"expires_ms": now}).encode()},
        "live": {"revision": 9, "value": json.dumps({"expires_ms": now + 1}).encode()},
        "missing": {"revision": 10, "value": b"{}"},
    }
    sources = {"captured_ms": now, "buckets": {"drill": buckets}, "events": []}
    records, starts, summaries = state_work(sources)
    expected = {name: {} for name in SCOPED_STATE_BUCKETS}
    expected["spoke-work"]["work-one"] = {"revision": 7, "state": "ready", "owner": "one"}
    expected[presence.BUCKET] = {
        "expired": {"revision": 8, "expires_ms": now, "lost": True},
        "live": {"revision": 9, "expires_ms": now + 1, "lost": False},
        "missing": {"revision": 10, "state": "settled", "lost": True},
    }
    assert (records, starts, summaries) == (
        [expected_work("spoke-work", "work-one", {"revision": 7, "state": "ready", "owner": "one"})],
        [],
        {"drill": expected},
    )


@pytest.mark.feature("drill-work-ledger")
def test_redis_claims_override_open_tasks_but_preserve_finished_claims_and_reclaim_fields(redis: Any) -> None:
    for task, owner, generation in [("active", "new", 3), ("done", "wrong", 9), ("orphan", "lease", 7)]:
        key = f"{PREFIX}:drill:claim:{task}"
        redis.set(key, owner)
        redis.set(key + ":generation", generation)
    redis.set(f"{PREFIX}:drill:claim:empty", "")
    redis.set(f"{PREFIX}:drill:claim:missing-generation", "lease")
    reclaim = {
        "task": "task-one",
        "action": "preserve",
        "reason": "hive lost",
        "generation": 3,
        "continue_from": "origin/preserved",
    }
    redis.hset(f"{PREFIX}:drill:reclaims", "new", json.dumps({**reclaim, "input_prompt": "private"}))
    tasks = [
        {"id": "active", "state": "working", "claimed_by": "old", "claim_generation": 1},
        {"id": "done", "done": True, "state": "working", "claimed_by": "finished", "claim_generation": 2},
        {"id": "declared"},
    ]
    records, reclaims = redis_tasks(redis, "drill", tasks)
    expected = [
        ("active", "working", "new", 3),
        ("declared", "claimed", "", 0),
        ("done", "done", "finished", 2),
        ("missing-generation", "claimed", "lease", 0),
        ("orphan", "claimed", "lease", 7),
    ]
    assert records == [
        expected_work("task", key, {"state": state, "owner": owner, "generation": generation})
        for key, state, owner, generation in expected
    ]
    assert reclaims == {"new": reclaim}


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("state", ["pending", "delivered", "confirmed", "done", "blocked", "handed_off", "cancelled"])
@pytest.mark.parametrize("all_swarms", [True, False])
def test_inbox_scope_receipts_and_explicit_closure_are_preserved(
    redis: Any, state: str, all_swarms: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work_sources, "ROW_BATCH", 3, raising=False)
    redis.hset(f"{PREFIX}:drill:agents", "member-one", "registered")
    for key, address in [
        ("matched", "member-one"),
        ("other", "engineer@other"),
        ("unknown", "external"),
        ("fallback", "unregistered"),
    ]:
        redis.hset(f"{INBOX}:item:{key}", mapping={"id": key, "address": address, "state": state, "text": "private"})
    sent = {
        key: {"value": json.dumps({"id": key, "type": "inbox.sent", "key": "unregistered"}).encode()}
        for key in ("matched", "fallback", "bus-only")
    }
    sent["ignored"] = {"value": b'{"id":"ignored","type":"inbox.confirmed"}'}
    sources = {
        "swarms": ["drill", "other"],
        "all_swarms": all_swarms,
        "buckets": {"drill": {"inbox": sent, "hive-presence": {}}, "other": {"inbox": {}, "hive-presence": {}}},
    }
    settled = "settled" if state in {"done", "blocked", "handed_off", "cancelled"} else state
    expected = [
        expected_work("inbox", "matched", {"state": settled, "owner": "member-one", "source": "redis"}),
        expected_work("inbox", "fallback", {"state": settled, "owner": "unregistered", "source": "redis"}),
        expected_work("inbox", "bus-only", {"state": "pending", "owner": "unregistered", "source": "nats"}),
        expected_work("inbox", "other", {"state": settled, "owner": "engineer@other", "source": "redis"}, "other"),
    ]
    if all_swarms:
        expected.append(
            expected_work("inbox", "unknown", {"state": settled, "owner": "external", "source": "redis"}, "")
        )
    assert inbox_work(redis, sources) == sorted(expected, key=lambda row: row["id"])


@pytest.mark.feature("drill-work-ledger")
def test_message_that_ended_after_the_listing_is_left_out(redis: Any) -> None:
    held = f"{INBOX}:item:held"
    redis.hset(held, mapping={"id": "held", "address": "eng-1@drill", "state": "pending"})
    sources = {"swarms": ["drill"], "all_swarms": False, "buckets": {"drill": {"inbox": {}, "hive-presence": {}}}}
    with patch.object(redis, "scan_iter", return_value=iter([f"{INBOX}:item:ended", held])):
        assert [row["key"] for row in inbox_work(redis, sources)] == ["held"]


@pytest.mark.feature("drill-message-keeps-its-swarm")
@pytest.mark.parametrize("all_swarms", [True, False])
@pytest.mark.parametrize(("state", "verdict"), [("done", "settled"), ("confirmed", "present"), (None, "lost")])
def test_a_message_keeps_its_swarm_after_its_owner_left(
    redis: Any, all_swarms: bool, state: str | None, verdict: str
) -> None:
    owner, item = "slave@323133-0467", f"{INBOX}:item:held"
    redis.hset(f"{PREFIX}:drill:config", "code", "323133")
    redis.hset(f"{PREFIX}:drill:agents", owner, "registered")
    redis.hset(item, mapping={"id": "held", "address": owner, "state": "confirmed"})
    sources = {
        "swarms": ["drill"],
        "all_swarms": all_swarms,
        "buckets": {"drill": {"inbox": {}, "hive-presence": {}}},
    }
    before, after = saved(), saved()
    before["work"] = inbox_work(redis, sources)
    redis.hdel(f"{PREFIX}:drill:agents", owner)
    if state is None:
        redis.delete(item)
    else:
        redis.hset(item, "state", state)
    after["work"] = inbox_work(redis, sources)
    result = compare_snapshots(before, after)
    assert {name: rows for name, rows in result.items() if rows} == {verdict: before["work"]}


@pytest.mark.feature("drill-message-keeps-its-swarm")
def test_a_scoped_copy_leaves_out_messages_of_another_swarms_agents(redis: Any) -> None:
    redis.hset(f"{PREFIX}:drill:config", "code", "323133")
    redis.hset(f"{INBOX}:item:foreign", mapping={"id": "foreign", "address": "slave@a1b2c3-0001", "state": "pending"})
    sources = {"swarms": ["drill"], "all_swarms": False, "buckets": {"drill": {"inbox": {}, "hive-presence": {}}}}
    assert inbox_work(redis, sources) == []


@pytest.mark.feature("drill-claim-marks-are-no-tasks")
def test_a_mark_beside_a_claim_is_no_task(redis: Any) -> None:
    claim = f"{PREFIX}:drill:claim:old-task"
    redis.set(claim, "engineer")
    redis.set(f"{claim}:generation", 3)
    redis.set(f"{claim}:refunded", 3)
    redis.set(f"{PREFIX}:drill:claim:returned:refunded", 1)
    records, _ = redis_tasks(redis, "drill", [{"id": "returned", "state": "open", "claim_generation": 1}])
    assert [(row["key"], row["owner"], row["generation"]) for row in records] == [
        ("old-task", "engineer", 3),
        ("returned", "", 1),
    ]


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("scope", [None, ["drill", "drill"]])
def test_bus_inventory_scope_counters_dead_letters_and_events_are_complete(redis: Any, scope: list[str] | None) -> None:
    redis.sadd(f"{PREFIX}:index", "redis", "drill")
    resources = (*[f"STATE_{name}" for name in SCOPED_STATE_BUCKETS], "EVENTS", "DEAD")
    infos: dict[str, Any] = {}
    for swarm in ("drill", "redis", "unused"):
        for resource in resources:
            count = 4 if resource == "DEAD" else 2 if resource == "EVENTS" else 0
            name = stream_name(swarm, resource)
            infos[name] = SimpleNamespace(
                config=SimpleNamespace(name=name),
                state=SimpleNamespace(messages=count, first_seq=1 if count else 0, last_seq=count + 2 if count else 0),
            )
    js = object()

    async def existing(client: Any, preferred: str, legacy: str) -> str:
        assert client is js
        assert preferred in infos
        assert legacy != preferred
        return preferred

    async def read_bucket(client: Any, info: Any, swarm: str, name: str) -> dict[str, Any]:
        assert client is js
        assert info is infos[stream_name(swarm, f"STATE_{name}")]
        return {name: {"revision": 7, "value": name.encode()}}

    def stored(*values: dict[str, Any]) -> list[Any]:
        return [SimpleNamespace(data=json.dumps(value).encode()) for value in values]

    async def read_messages(client: Any, info: Any) -> list[Any]:
        assert client is js
        assert info.config.name in {stream_name(swarm, "DEAD") for swarm in ("drill", "redis")}
        letters = [{"type": "dead_lettered", "id": name} for name in ("z", "z", "a")]
        return stored(*letters, {"type": "task.offered", "id": "ignored"})

    async def read_events(client: Any, stream: str, wanted: str) -> list[Any]:
        assert client is js
        assert (stream, wanted) in {
            (stream_name(swarm, "EVENTS"), f"swarm.{swarm}.events.execution.>") for swarm in ("drill", "redis")
        }
        return stored(event(), {"type": "inbox.sent"})

    with (
        patch("scripts.drills.work_sources.inventory", new=AsyncMock(return_value=infos)),
        patch("scripts.drills.work_sources.discover_swarms", new=AsyncMock(return_value=["drill"])) as discover,
        patch("scripts.drills.work_sources.nats_names.read_stream", new=AsyncMock(side_effect=existing)),
        patch("scripts.drills.work_sources.bucket", new=AsyncMock(side_effect=read_bucket)),
        patch("scripts.drills.work_sources.messages", new=AsyncMock(side_effect=read_messages)),
        patch("scripts.drills.work_sources.filtered", new=AsyncMock(side_effect=read_events)),
        patch("scripts.drills.work_sources.presence.now_ms", return_value=12345),
    ):
        result = asyncio.run(bus_sources(js, redis, scope))
    names = ["drill", "redis"] if scope is None else ["drill"]
    if scope is None:
        discover.assert_awaited_once_with(js)
    else:
        discover.assert_not_awaited()
    raw_event = event()
    summary = {**raw_event, "data": {key: value for key, value in raw_event["data"].items() if key != "input_prompt"}}
    counters = {
        name: {"messages": info.state.messages, "first_seq": info.state.first_seq, "last_seq": info.state.last_seq}
        for name, info in infos.items()
    }
    assert result == {
        "swarms": names,
        "captured_ms": 12345,
        "all_swarms": scope is None,
        "streams": counters,
        "buckets": {
            swarm: {name: {name: {"revision": 7, "value": name.encode()}} for name in SCOPED_STATE_BUCKETS}
            for swarm in names
        },
        "events": [summary for _ in names],
        "dead": {
            stream_name(swarm, "DEAD"): {"messages": 4, "first_seq": 1, "last_seq": 6, "count": 2, "ids": ["a", "z"]}
            for swarm in names
        },
    }


@pytest.mark.feature("drill-work-ledger")
def test_bus_capture_refuses_an_empty_scope(redis: Any) -> None:
    with (
        patch("scripts.drills.work_sources.inventory", new=AsyncMock(return_value={})),
        patch("scripts.drills.work_sources.discover_swarms", new=AsyncMock(return_value=[])),
    ):
        with pytest.raises(ValueError, match="^no scoped swarms found$"):
            asyncio.run(bus_sources(object(), redis, None))
        with pytest.raises(ValueError, match="^no scoped swarms found$"):
            asyncio.run(bus_sources(object(), redis, []))
