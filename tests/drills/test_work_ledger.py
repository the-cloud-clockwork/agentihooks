import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import nats
import pytest
from nats.js import JetStreamContext

from scripts.drills import work_sources
from scripts.drills.work_compare import compare_snapshots
from scripts.drills.work_ledger import compare, main, snapshot
from scripts.drills.work_registry import registry_work
from scripts.drills.work_sources import event_summary
from scripts.events import nats_batch
from scripts.events.config import BusConfig
from scripts.events.dead import dead_letter
from scripts.events.envelope import Envelope
from scripts.events.nats import NatsBus, open_bus
from scripts.events.subjects import stream_name, subject
from scripts.inbox.store import PREFIX as INBOX
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import PREFIX
from tests.events.nats_server import running


def event(kind: str, key: str, **data: Any) -> Envelope:
    return Envelope(f"{kind}:{key}", kind, "drill", "execution", key, 1, 100, "hive-one", data)


@pytest.fixture(params=["memory", "records"])
def live(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[tuple[NatsBus, Any, str]]:
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering
    from tests.store_double import StoreDouble

    with running(tmp_path / "jetstream") as url:
        bus = open_bus(BusConfig(backend="nats", url=url, scoped=True))
        bus.for_swarm("drill")
        if request.param == "records":
            records = Answering(bus, "drill-records")
            records.provision()
            records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
            client = StoreClient(lambda: records)
        else:
            client = StoreDouble()
        try:
            yield bus, client, url
        finally:
            bus.close()


def capture(url: str, client: Any, tasks: list[dict[str, Any]] | None = None, discover: bool = False) -> dict[str, Any]:
    async def read() -> dict[str, Any]:
        nc = await nats.connect(url)
        try:
            js = nc.jetstream()
            with (
                patch.object(js, "publish", side_effect=AssertionError("published")),
                patch.object(js, "add_stream", side_effect=AssertionError("created stream")),
                patch.object(js, "add_consumer", side_effect=AssertionError("created consumer")),
                patch.object(js, "create_key_value", side_effect=AssertionError("created bucket")),
            ):
                return await snapshot(js, client, swarms=None if discover else ["drill"], tasks={"drill": tasks or []})
        finally:
            await nc.close()

    return asyncio.run(read())


def seed(bus: NatsBus, client: Any) -> None:
    scoped = bus.for_swarm("drill")
    scoped.state("spoke-work").create(
        "work-one", json.dumps({"state": "claimed", "owner": "hive-one", "name": "engineer-one"}).encode()
    )
    scoped.state("spoke-pending").create(
        "hive-one", json.dumps({"event": event("task.offered", "task-one").to_dict(), "attempt": 1}).encode()
    )
    client.set(f"{PREFIX}:drill:claim:task-one", "engineer-one")
    client.set(f"{PREFIX}:drill:claim:task-one:generation", "1")
    client.hset(
        f"{INBOX}:item:mail-one",
        mapping={"id": "mail-one", "address": "eng-1@drill", "state": "read", "text": "private payload"},
    )


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_reads_live_sources_without_mutation(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    seed(bus, client)
    tasks = [{"id": "task-one", "state": "claimed", "claimed_by": "engineer-one", "claim_generation": 1}]
    before = client.hgetall(f"{INBOX}:item:mail-one")
    records = client.store.records
    held = records.below("")
    with patch.object(client.store, "transact", side_effect=AssertionError("wrote records")):
        result = capture(url, client, tasks)
        again = capture(url, client, tasks)
    assert result["version"] == 1
    assert {row["kind"] for row in result["work"]} >= {"spoke-work", "spoke-pending", "inbox", "task"}
    assert result["streams"][stream_name("drill", "STATE_spoke-work")]["last_seq"] == 1
    assert "private payload" not in json.dumps(result)
    assert client.hgetall(f"{INBOX}:item:mail-one") == before
    assert held
    assert records.below("") == held
    for captured in (result, again):
        captured["streams"].pop("KV_drill-records", None)
    assert again["streams"] == result["streams"]
    assert compare(result, again)["lost"] == []


@pytest.mark.parametrize("fault", ["lost", "duplicate", "dead"])
@pytest.mark.feature("drill-work-ledger")
def test_planted_faults_fail_comparison_and_cli(
    live: tuple[NatsBus, Any, str], tmp_path: Path, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    bus, client, url = live
    seed(bus, client)
    before = capture(url, client)
    scoped = bus.for_swarm("drill")
    if fault == "lost":

        async def purge() -> None:
            nc = await nats.connect(url)
            try:
                await nc.jetstream().purge_stream(stream_name("drill", "STATE_spoke-work"))
            finally:
                await nc.close()

        asyncio.run(purge())
    elif fault == "duplicate":
        for key in ("execution-one", "execution-two"):
            started = event("execution.started", key, name="engineer-one", generation=1, hive="hive-one")
            scoped.events.publish(subject("drill", "execution", "started"), started)
    else:
        letter = dead_letter(event("task.offered", "task-one"), "ready", 5)
        scoped.dead.publish(subject("drill", "dead", "ready"), letter)
    after = capture(url, client)
    result = compare(before, after)
    field = {"lost": "lost", "duplicate": "duplicates", "dead": "dead_grew"}[fault]
    assert result[field]
    first, last = tmp_path / "before.json", tmp_path / "after.json"
    first.write_text(json.dumps(before))
    last.write_text(json.dumps(after))
    assert main(["compare", str(first), str(last)]) == 1
    assert json.loads(capsys.readouterr().out)[field] == result[field]


@pytest.mark.feature("drill-work-ledger")
def test_terminal_evidence_and_new_claim_generation_are_classified(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    seed(bus, client)
    original = [{"id": "task-one", "state": "claimed", "claimed_by": "engineer-one", "claim_generation": 1}]
    before = capture(url, client, original)
    client.hset(f"{INBOX}:item:mail-one", "state", "done")
    client.set(f"{PREFIX}:drill:claim:task-one", "engineer-two")
    client.set(f"{PREFIX}:drill:claim:task-one:generation", "2")
    after = capture(
        url, client, [{"id": "task-one", "state": "claimed", "claimed_by": "engineer-two", "claim_generation": 2}]
    )
    result = compare(before, after)
    assert any(row["kind"] == "inbox" for row in result["settled"])
    assert any(row["kind"] == "task" for row in result["reclaimed"])
    assert any(row["kind"] == "spoke-work" for row in result["present"])
    assert result["lost"] == result["duplicates"] == result["dead_grew"] == []
    done = capture(url, client, [{"id": "task-one", "state": "done", "done": True}])
    assert any(row["kind"] == "task" for row in compare(before, done)["settled"])


@pytest.mark.feature("drill-work-ledger")
def test_start_revisions_and_dead_payload_parts_are_not_duplicates(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    scoped = bus.for_swarm("drill")
    started = event("execution.started", "execution-one", name="engineer-one", generation=1, hive="hive-one")
    value = json.dumps(started.to_dict()).encode()
    store = scoped.state("execution-starts")
    revision = store.create("start-one", value)
    store.update("start-one", value, revision)
    scoped.events.publish(subject("drill", "execution", "started"), started)
    before = capture(url, client)
    part = event("dead_payload_chunk", "part-one")
    scoped.dead.publish(subject("drill", "dead", "parts"), part)
    result = compare(before, capture(url, client))
    assert result["duplicates"] == result["dead_grew"] == []


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_does_not_skip_records_after_deleted_sequences(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    store = bus.for_swarm("drill").state("spoke-work")
    for key in ("first", "hole", "last"):
        store.create(key, b'{"state":"ready"}')

    async def delete() -> None:
        nc = await nats.connect(url)
        try:
            await nc.jetstream().delete_msg(stream_name("drill", "STATE_spoke-work"), 2)
        finally:
            await nc.close()

    asyncio.run(delete())
    rows = capture(url, client)["work"]
    assert {row["key"] for row in rows if row["kind"] == "spoke-work"} == {"first", "last"}


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_takes_the_latest_value_of_a_key_rewritten_past_its_history(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    state = bus.for_swarm("drill").state("spoke-work")
    revision = state.create("work-one", b'{"state":"claimed"}')
    listing = work_sources.inventory

    async def rewritten(js: Any) -> dict[str, Any]:
        nonlocal revision
        found = await listing(js)
        for _ in range(70):
            revision = state.update("work-one", b'{"state":"launching"}', revision)
        return found

    with patch.object(work_sources, "inventory", new=rewritten):
        rows = capture(url, client)["work"]
    assert [(row["state"], row["revision"]) for row in rows if row["kind"] == "spoke-work"] == [("launching", revision)]


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_leaves_out_a_key_deleted_during_the_read(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    stream = stream_name("drill", "STATE_spoke-work")
    for key in ("kept", "ended"):
        bus.for_swarm("drill").state("spoke-work").create(key, b'{"state":"ready"}')
    read = nats_batch.one_by_one

    async def ending(js: Any, name: str, subjects: list[str]) -> Any:
        if name == stream:
            await js.purge_stream(stream, subject=subject("drill", "state", "spoke-work", "ended"))
        return await read(js, name, subjects)

    with patch.object(nats_batch, "one_by_one", new=ending):
        rows = capture(url, client)["work"]
    assert [row["key"] for row in rows if row["kind"] == "spoke-work"] == ["kept"]


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_fails_when_a_listed_key_stays_unreadable(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    lost = subject("drill", "state", "spoke-work", "lost")
    for key in ("kept", "lost"):
        bus.for_swarm("drill").state("spoke-work").create(key, b'{"state":"ready"}')
    read = nats_batch.one_by_one

    async def losing(js: Any, name: str, subjects: list[str]) -> Any:
        found = await read(js, name, subjects)
        return [None if address == lost else last for address, last in zip(subjects, found, strict=True)]

    with patch.object(nats_batch, "one_by_one", new=losing):
        with pytest.raises(RuntimeError, match="lost 1 listed keys during capture"):
            capture(url, client)


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_reads_more_than_one_page_of_every_source(
    live: tuple[NatsBus, Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    bus, client, url = live
    scoped = bus.for_swarm("drill")
    for name in ("PAGE", "SPAN"):
        monkeypatch.setattr(work_sources, name, 16, raising=False)
    names = [f"item-{number:02}" for number in range(40)]
    for name in names:
        scoped.state("spoke-work").create(name, b'{"state":"ready"}')
        scoped.events.publish(subject("drill", "task", "offered"), event("task.offered", name))
        scoped.events.publish(subject("drill", "execution", "started"), event("execution.started", name))
        letter = dead_letter(event("task.offered", name), "ready", 5)
        scoped.dead.publish(subject("drill", "dead", "ready"), letter)
    result = capture(url, client)
    assert sorted(row["key"] for row in result["work"] if row["kind"] == "spoke-work") == names
    assert [row["key"] for row in result["events"]] == names
    assert [letters["count"] for letters in result["dead"].values()] == [40]


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_leaves_other_events_unread(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    events = bus.for_swarm("drill").events
    events.publish(subject("drill", "task", "offered"), event("task.offered", "task-one"))
    events.publish(subject("drill", "execution", "started"), event("execution.started", "execution-one"))
    read = JetStreamContext.get_msg
    seen: list[str] = []

    async def recorded(js: Any, name: str, *args: Any, **kwargs: Any) -> Any:
        message = await read(js, name, *args, **kwargs)
        if name == stream_name("drill", "EVENTS"):
            seen.append(cast(str, message.subject))
        return message

    with patch.object(JetStreamContext, "get_msg", new=recorded):
        result = capture(url, client)
    assert seen == ["swarm.drill.events.execution.started"]
    assert [row["key"] for row in result["events"]] == ["execution-one"]


@pytest.mark.feature("drill-work-ledger")
def test_missing_sources_and_incompatible_snapshots_fail(live: tuple[NatsBus, Any, str]) -> None:
    _, client, url = live
    with patch.object(client, "scan_iter", side_effect=RuntimeError("Redis unreadable")):
        with pytest.raises(RuntimeError, match="Redis unreadable"):
            capture(url, client)
    with pytest.raises(ValueError, match="version"):
        compare({"version": 2}, {"version": 1})


@pytest.mark.feature("drill-work-ledger")
def test_published_start_and_exit_are_evidence_after_state_loss(live: tuple[NatsBus, Any, str]) -> None:
    from scripts.hive.execution_events import started

    bus, client, url = live
    initial = event("execution.started", "execution-one", name="engineer-one", generation=1, hive="hive-one")
    started(cast(Any, bus), initial)
    before = capture(url, client)

    async def purge() -> None:
        nc = await nats.connect(url)
        try:
            await nc.jetstream().purge_stream(stream_name("drill", "STATE_execution-starts"))
        finally:
            await nc.close()

    asyncio.run(purge())
    retained = compare(before, capture(url, client))
    assert retained["lost"] == []
    assert any(row["kind"] == "execution-starts" for row in retained["present"])
    exited = event("execution.exited", "execution-one", name="engineer-one", generation=1)
    bus.for_swarm("drill").events.publish(subject("drill", "execution", "exited"), exited)
    assert any(row["kind"] == "execution-starts" for row in compare(before, capture(url, client))["settled"])


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_cli_writes_new_file_and_compare_passes(
    live: tuple[NatsBus, Any, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bus, client, url = live
    seed(bus, client)
    first, last = tmp_path / "before.json", tmp_path / "after.json"
    with (
        patch(
            "scripts.drills.work_ledger.BusConfig.from_environ",
            return_value=BusConfig(backend="nats", url=url, scoped=True),
        ),
        patch("scripts.drills.work_ledger.store.redis_client", return_value=client),
        patch("scripts.drills.work_ledger.ledger.resource", return_value=[]),
    ):
        assert main(["snapshot", "--swarm", "drill", "--out", str(first)]) == 0
        assert main(["snapshot", "--swarm", "drill", "--out", str(last)]) == 0
        with pytest.raises(FileExistsError):
            main(["snapshot", "--swarm", "drill", "--out", str(first)])
    assert main(["compare", str(first), str(last)]) == 0
    assert json.loads(capsys.readouterr().out)["lost"] == []


@pytest.mark.feature("drill-work-ledger")
def test_overwritten_start_cannot_hide_a_duplicate_or_lost_execution(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    store = bus.for_swarm("drill").state("execution-starts")
    first = event("execution.started", "first-execution", name="engineer-one", generation=1)
    revision = store.create("same-generation", first.encode())
    before = capture(url, client)
    replacement = event("execution.started", "second-execution", name="engineer-one", generation=1)
    store.update("same-generation", replacement.encode(), revision)
    result = compare(before, capture(url, client))
    assert result["lost"]
    assert len(result["duplicates"]) == 1


async def purge_source(url: str, resource: str) -> None:
    nc = await nats.connect(url)
    try:
        await nc.jetstream().purge_stream(stream_name("drill", resource))
    finally:
        await nc.close()


@pytest.mark.parametrize("source", ["stream", "marker"])
@pytest.mark.feature("drill-work-ledger")
def test_stream_only_execution_loss_and_orphan_markers_are_visible(live: tuple[NatsBus, Any, str], source: str) -> None:
    bus, client, url = live
    scoped = bus.for_swarm("drill")
    if source == "stream":
        initial = event("execution.started", "execution-one", name="engineer-one", generation=1)
        scoped.events.publish(subject("drill", "execution", "started"), initial)
        resource, kind = "EVENTS", "execution"
    else:
        scoped.state("hive-executions").create("orphaned-publication", b"sent")
        resource, kind = "STATE_hive-executions", "hive-executions"
    before = capture(url, client)
    asyncio.run(purge_source(url, resource))
    result = compare(before, capture(url, client))
    assert any(row["kind"] == kind for row in result["lost"])


@pytest.mark.feature("drill-work-ledger")
def test_pending_launch_clear_preserves_work(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    seed(bus, client)
    before = capture(url, client)
    scoped = bus.for_swarm("drill")
    initial = event(
        "execution.started", "execution-one", task="task-one", task_generation=1, name="engineer-one", hive="hive-one"
    )
    work_store = scoped.state("spoke-work")
    old = work_store.get("work-one")
    assert old is not None
    work_store.update(
        "work-one",
        json.dumps({"state": "started", "claim_revision": 1, "event": initial.to_dict()}).encode(),
        old.revision,
    )
    scoped.events.publish(subject("drill", "execution", "started"), initial)
    pending = scoped.state("spoke-pending")
    old = pending.get("hive-one")
    assert old is not None
    pending.update("hive-one", b"{}", old.revision)
    result = compare(before, capture(url, client))
    assert result["lost"] == []
    assert any(row["kind"] == "spoke-pending" for row in result["settled"])


@pytest.mark.feature("drill-work-ledger")
def test_production_started_record_has_recoverable_execution_identity(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    scoped = bus.for_swarm("drill")
    initial = event(
        "execution.started", "execution-one", task="task-one", task_generation=1, name="engineer-one", hive="hive-one"
    )
    scoped.state("spoke-work").create(
        "work-one",
        json.dumps({"state": "started", "claim_revision": 1, "event": initial.to_dict(), "launch": {}}).encode(),
    )
    scoped.events.publish(subject("drill", "execution", "started"), initial)
    before = capture(url, client)
    row = next(row for row in before["work"] if row["kind"] == "spoke-work")
    assert (row["execution"], row["task_generation"], row["name"]) == ("execution-one", 1, "engineer-one")
    asyncio.run(purge_source(url, "STATE_spoke-work"))
    result = compare(before, capture(url, client))
    assert result["lost"] == []
    assert any(row["kind"] == "spoke-work" for row in result["present"])
    scoped.events.publish(subject("drill", "execution", "exited"), event("execution.exited", "execution-one"))
    assert any(row["kind"] == "spoke-work" for row in compare(before, capture(url, client))["settled"])


@pytest.mark.parametrize("completed_generation", [1, 2])
@pytest.mark.feature("drill-work-ledger")
def test_only_matching_task_generation_settles_missing_execution(
    live: tuple[NatsBus, Any, str], completed_generation: int
) -> None:
    bus, client, url = live
    initial = event(
        "execution.started", "execution-one", task="task-one", task_generation=1, name="engineer-one", hive="hive-one"
    )
    bus.for_swarm("drill").state("spoke-work").create(
        "work-one", json.dumps({"state": "started", "event": initial.to_dict()}).encode()
    )
    before = capture(
        url, client, [{"id": "task-one", "state": "claimed", "claimed_by": "engineer-one", "claim_generation": 1}]
    )
    asyncio.run(purge_source(url, "STATE_spoke-work"))
    after = capture(
        url,
        client,
        [{"id": "task-one", "state": "done", "claimed_by": "engineer-one", "claim_generation": completed_generation}],
    )
    result = compare(before, after)
    if completed_generation == 1:
        assert result["lost"] == []
        assert any(row["kind"] == "spoke-work" for row in result["settled"])
    else:
        assert any(row["kind"] == "spoke-work" for row in result["lost"])


@pytest.mark.feature("drill-work-ledger")
def test_scoped_snapshot_excludes_unrelated_inbox_items(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    seed(bus, client)
    client.hset(
        f"{INBOX}:item:foreign-mail", mapping={"id": "foreign-mail", "address": "eng-1@other", "state": "pending"}
    )
    before = capture(url, client)
    assert all(row["key"] != "foreign-mail" for row in before["work"])
    whole = capture(url, client, discover=True)
    assert any(row["key"] == "foreign-mail" for row in whole["work"])
    client.delete(f"{INBOX}:item:foreign-mail")
    assert compare(before, capture(url, client))["lost"] == []


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_lists_messages_of_the_swarm_and_its_hives_by_full_name(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    seed(bus, client)
    bus.for_swarm("drill").state("hive-presence").create("hive-one", b'{"expires_ms":1}')
    client.hset(
        f"{ROOT}:hive:hive-one:inbox:item:hive-mail",
        mapping={"id": "hive-mail", "address": "eng-1@drill", "state": "pending"},
    )
    with patch.object(client, "scan_iter", wraps=client.scan_iter) as scan:
        rows = capture(url, client)["work"]
    assert {row["key"]: row["state"] for row in rows if row["kind"] == "inbox"} == {
        "mail-one": "read",
        "hive-mail": "pending",
    }
    assert [asked.kwargs["match"] for asked in scan.call_args_list if asked.kwargs["match"].startswith("*")] == []


@pytest.mark.parametrize(
    "missing",
    ["work", "starts", "events", "dead", "streams", "swarms", "buckets", "reclaims", "captured_ms", "stream", "bucket"],
)
@pytest.mark.feature("drill-work-ledger")
def test_incomplete_snapshots_are_refused(live: tuple[NatsBus, Any, str], missing: str) -> None:
    _, client, url = live
    before = capture(url, client)
    incomplete = json.loads(json.dumps(before))
    if missing == "stream":
        del incomplete["streams"][stream_name("drill", "EVENTS")]
    elif missing == "bucket":
        del incomplete["buckets"]["drill"]["spoke-work"]
    else:
        del incomplete[missing]
    with pytest.raises(ValueError, match="snapshot"):
        compare(before, incomplete)


@pytest.mark.feature("drill-work-ledger")
def test_empty_snapshot_scope_is_refused() -> None:
    empty = {
        "version": 1,
        "captured_ms": 1,
        "swarms": [],
        "work": [],
        "starts": [],
        "events": [],
        "streams": {},
        "buckets": {},
        "reclaims": {},
        "registry": {},
        "dead": {},
    }
    with pytest.raises(ValueError, match="scope"):
        compare_snapshots(empty, empty)


@pytest.mark.feature("drill-work-ledger")
def test_restored_older_pending_tombstone_does_not_settle_offer(live: tuple[NatsBus, Any, str]) -> None:
    bus, client, url = live
    pending = bus.for_swarm("drill").state("spoke-pending")
    revision = pending.create("hive-one", b"{}")
    older = capture(url, client)
    pending.update(
        "hive-one", json.dumps({"event": event("task.offered", "offer-one").to_dict(), "attempt": 1}).encode(), revision
    )
    before = capture(url, client)
    result = compare(before, older)
    assert any(row["kind"] == "spoke-pending" for row in result["lost"])


@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.feature("drill-work-ledger")
def test_successor_claim_needs_recorded_continuation_to_reclaim_execution(
    live: tuple[NatsBus, Any, str], recorded: bool
) -> None:
    bus, client, url = live
    initial = event(
        "execution.started", "execution-one", task="task-one", task_generation=1, name="engineer-one", hive="hive-one"
    )
    bus.for_swarm("drill").state("spoke-work").create(
        "work-one", json.dumps({"state": "started", "event": initial.to_dict()}).encode()
    )
    before = capture(
        url, client, [{"id": "task-one", "state": "claimed", "claimed_by": "engineer-one", "claim_generation": 1}]
    )
    asyncio.run(purge_source(url, "STATE_spoke-work"))
    client.set(f"{PREFIX}:drill:claim:task-one", "engineer-two")
    client.set(f"{PREFIX}:drill:claim:task-one:generation", "2")
    if recorded:
        client.hset(
            f"{PREFIX}:drill:reclaims",
            "engineer-two",
            json.dumps({"continue_from": "origin/engineer-one", "reason": "retained work"}),
        )
    after = capture(
        url, client, [{"id": "task-one", "state": "claimed", "claimed_by": "engineer-two", "claim_generation": 2}]
    )
    result = compare(before, after)
    if recorded:
        assert result["lost"] == []
        assert any(row["kind"] == "execution" for row in result["reclaimed"])
    else:
        assert any(row["kind"] == "execution" for row in result["lost"])


@pytest.mark.parametrize("state", ["read", "confirmed"])
@pytest.mark.feature("drill-work-ledger")
def test_confirmed_receipt_does_not_settle_missing_inbox_work(
    live: tuple[NatsBus, Any, str], tmp_path: Path, state: str
) -> None:
    import hashlib

    bus, client, url = live
    seed(bus, client)
    sent = Envelope("mail-one", "inbox.sent", "drill", "inbox", "eng-1@drill", 1, 100, "sender", {})
    inbox = bus.for_swarm("drill").state("inbox")
    inbox.create("mail-one", json.dumps(sent.to_dict()).encode())
    delivery = "delivery." + hashlib.sha256(json.dumps(("drill", sent.key, sent.id)).encode()).hexdigest()
    inbox.create(delivery, json.dumps({"confirmed": True}).encode())
    client.hset(f"{INBOX}:item:mail-one", "state", state)
    before = capture(url, client)
    client.delete(f"{INBOX}:item:mail-one")
    after = capture(url, client)
    result = compare(before, after)
    assert any(row["kind"] == "inbox" and row["key"] == "mail-one" for row in result["lost"])
    assert not any(row["kind"] == "inbox" for row in result["settled"])
    for name, value in (("before", before), ("after", after)):
        (tmp_path / name).write_text(json.dumps(value))
    assert main(["compare", str(tmp_path / "before"), str(tmp_path / "after")]) == 1


@pytest.mark.parametrize("backend", ["redis", "bus"])
@pytest.mark.feature("drill-work-ledger")
def test_live_execution_registry_loss_is_not_hidden_by_start_history(
    live: tuple[NatsBus, Any, str], monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    from scripts.events.redis_state import RedisStateStore

    bus, client, url = live
    seed(bus, client)
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", backend)
    started = event("execution.started", "execution-one", task="task-one", name="engineer-one", hive="hive-one")
    bus.for_swarm("drill").events.publish(subject("drill", "execution", "started"), started)
    states = RedisStateStore(client, "fencing") if backend == "redis" else bus.state("fencing")
    document = {
        "executions": {
            "execution-one": {
                "execution_id": "execution-one",
                "generation": 1,
                "state": "running",
                "name": "engineer-one",
                "task": "task-one",
                "hive": "hive-one",
            }
        },
        "archive": {},
    }
    states.create("drill", json.dumps(document).encode())
    before = capture(url, client)
    assert any(row["kind"] == "live-execution" for row in before["work"])
    entry = states.get("drill")
    assert entry is not None
    document["executions"] = {}
    states.update("drill", json.dumps(document).encode(), entry.revision)
    after = capture(url, client)
    result = compare(before, after)
    assert any(row["kind"] == "live-execution" and row["execution"] == "execution-one" for row in result["lost"])
    assert after["starts"] == before["starts"]


@pytest.mark.parametrize("generation", [1, 2])
@pytest.mark.feature("drill-work-ledger")
def test_registry_archive_settlement_requires_matching_execution_generation(
    live: tuple[NatsBus, Any, str], generation: int
) -> None:
    from scripts.events.redis_state import RedisStateStore

    _, client, url = live
    states = RedisStateStore(client, "fencing")
    row = {
        "execution_id": "execution-one",
        "generation": 1,
        "state": "working",
        "name": "engineer-one",
        "task": "task-one",
        "hive": "hive-one",
    }
    states.create("drill", json.dumps({"executions": {"execution-one": row}}).encode())
    before = capture(url, client)
    entry = states.get("drill")
    assert entry is not None
    states.create(
        "archive-one",
        json.dumps(
            {
                "rows": {"execution-one": {**row, "state": "finished", "generation": generation}},
                "removed": [],
                "parent": "",
            }
        ).encode(),
    )
    states.update("drill", json.dumps({"executions": {}, "archive_ref": "archive-one"}).encode(), entry.revision)
    result = compare(before, capture(url, client))
    expected = "settled" if generation == 1 else "lost"
    assert any(row["kind"] == "live-execution" for row in result[expected])
    entry = states.get("drill")
    assert entry is not None
    states.update("drill", json.dumps({"executions": {}, "archive_ref": "missing-archive"}).encode(), entry.revision)
    with pytest.raises(RuntimeError, match="execution registry could not be read.*archive"):
        capture(url, client)


@pytest.mark.parametrize("layout", ["legacy", "records"])
@pytest.mark.feature("drill-work-ledger")
def test_registry_layouts_are_observed_without_writes(live: tuple[NatsBus, Any, str], layout: str) -> None:
    from scripts.tick.adapters.records_redis import LAYOUT, META, fence_key

    _, client, url = live
    row = {
        "execution_id": "execution-one",
        "generation": 1,
        "state": "working",
        "name": "engineer-one",
        "task": "task-one",
        "hive": "hive-one",
        "input_prompt": "private payload",
    }
    if layout == "records":
        client.hset(fence_key("drill", META), LAYOUT, json.dumps({"r": 1, "v": "records"}))
        key = fence_key("drill", "executions")
        client.hset(key, "execution-one", json.dumps({"r": 1, "v": row}))
    else:
        key = f"{PREFIX}:drill:executions"
        client.hset(key, "execution-one", json.dumps(row))
    keys = sorted(client.scan_iter())
    with patch.object(client, "hset", side_effect=AssertionError("wrote registry")):
        before = capture(url, client)
    assert sorted(client.scan_iter()) == keys
    assert "private payload" not in json.dumps(before)
    assert any(row["kind"] == "live-execution" for row in before["work"])
    client.hdel(key, "execution-one")
    after = capture(url, client)
    assert any(row["kind"] == "live-execution" for row in compare(before, after)["lost"])
    del after["registry"]
    with pytest.raises(ValueError, match="registry"):
        compare(before, after)


@pytest.mark.parametrize("matching", [True, False])
@pytest.mark.feature("drill-work-ledger")
def test_pending_slot_reuse_keeps_only_the_matching_started_offer(
    live: tuple[NatsBus, Any, str], matching: bool
) -> None:
    from dataclasses import replace

    bus, client, url = live
    scoped = bus.for_swarm("drill")
    pending = scoped.state("spoke-pending")
    offer = event("task.offered", "task-one", task_generation=1)
    pending.create("hive-one", json.dumps({"event": offer.to_dict(), "attempt": 1}).encode())
    before = capture(url, client)
    started = replace(
        event("execution.started", "execution-one", task="task-one", task_generation=1, name="engineer-one"),
        cause=offer.id if matching else "unrelated-offer",
    )
    scoped.state("spoke-work").create(
        "work-one", json.dumps({"state": "started", "event": started.to_dict(), "claim_revision": 1}).encode()
    )
    scoped.events.publish(subject("drill", "execution", "started"), started)
    entry = pending.get("hive-one")
    assert entry is not None
    second = event("task.offered", "task-two", task_generation=1)
    pending.update("hive-one", json.dumps({"event": second.to_dict(), "attempt": 1}).encode(), entry.revision)
    result = compare(before, capture(url, client))
    expected = "present" if matching else "lost"
    assert any(row["kind"] == "spoke-pending" for row in result[expected])


@pytest.mark.feature("drill-work-ledger")
def test_event_summary_preserves_cause_without_private_payload() -> None:
    raw = {
        "id": "start-one",
        "type": "execution.started",
        "swarm": "drill",
        "key": "execution-one",
        "version": 1,
        "author": "hive-one",
        "cause": "offer-one",
        "data": {"generation": 2, "input_prompt": "private payload"},
    }
    assert event_summary(raw) == {
        "id": "start-one",
        "type": "execution.started",
        "swarm": "drill",
        "key": "execution-one",
        "version": 1,
        "author": "hive-one",
        "cause": "offer-one",
        "data": {"generation": 2},
    }


@pytest.mark.feature("drill-work-ledger")
def test_registry_summary_fences_execution_identity_without_private_payload() -> None:
    rows = registry_work(
        "drill",
        {
            "old": {
                "execution_id": "execution-one",
                "generation": 1,
                "state": "ended",
                "input_prompt": "private payload",
            },
            "new": {
                "execution_id": "execution-one",
                "generation": 2,
                "state": "working",
                "input_prompt": "private payload",
            },
        },
    )
    assert {row["execution"] for row in rows} == {"execution-one"}
    assert {(row["generation"], row["state"]) for row in rows} == {(1, "settled"), (2, "working")}
    assert len({row["id"] for row in rows}) == 2
    assert all(json.loads(row["key"]) == ["execution-one", row["generation"]] for row in rows)
    assert "private payload" not in json.dumps(rows)
