import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import fakeredis
import nats
import pytest

from scripts.drills.work_ledger import compare, main, snapshot
from scripts.events.config import BusConfig
from scripts.events.dead import dead_letter
from scripts.events.envelope import Envelope
from scripts.events.nats import NatsBus, open_bus
from scripts.events.subjects import stream_name, subject
from scripts.inbox.store import PREFIX as INBOX
from scripts.swarm.store import PREFIX
from tests.events.nats_server import running

pytestmark = pytest.mark.feature("drill-work-ledger")


def event(kind: str, key: str, **data: Any) -> Envelope:
    return Envelope(key, kind, "drill", "execution", key, 1, 100, "hive-one", data)


@pytest.fixture
def live(tmp_path: Path) -> Iterator[tuple[NatsBus, Any, str]]:
    with running(tmp_path / "jetstream") as url:
        bus = open_bus(BusConfig(backend="nats", url=url, scoped=True))
        bus.for_swarm("drill")
        try:
            yield bus, fakeredis.FakeRedis(decode_responses=True), url
        finally:
            bus.close()


def capture(url: str, redis: Any, tasks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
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
                return await snapshot(js, redis, swarms=["drill"], tasks={"drill": tasks or []})
        finally:
            await nc.close()

    return asyncio.run(read())


def seed(bus: NatsBus, redis: Any) -> None:
    scoped = bus.for_swarm("drill")
    scoped.state("spoke-work").create(
        "work-one", json.dumps({"state": "claimed", "owner": "hive-one", "name": "engineer-one"}).encode()
    )
    scoped.state("spoke-pending").create(
        "hive-one", json.dumps({"event": event("task.offered", "task-one").to_dict(), "attempt": 1}).encode()
    )
    redis.set(f"{PREFIX}:drill:claim:task-one", "engineer-one")
    redis.set(f"{PREFIX}:drill:claim:task-one:generation", "1")
    redis.hset(
        f"{INBOX}:item:mail-one",
        mapping={"id": "mail-one", "address": "eng-1@drill", "state": "read", "text": "private payload"},
    )


def test_snapshot_reads_live_sources_without_mutation(live: tuple[NatsBus, Any, str]) -> None:
    bus, redis, url = live
    seed(bus, redis)
    before = redis.dump(f"{INBOX}:item:mail-one")
    commands: list[str] = []
    execute = redis.execute_command

    def recorded(*args: Any, **kwargs: Any) -> Any:
        commands.append(str(args[0]).lower())
        return execute(*args, **kwargs)

    with patch.object(redis, "execute_command", side_effect=recorded):
        result = capture(
            url, redis, [{"id": "task-one", "state": "claimed", "claimed_by": "engineer-one", "claim_generation": 1}]
        )
    assert result["version"] == 1
    assert {row["kind"] for row in result["work"]} >= {"spoke-work", "spoke-pending", "inbox", "task"}
    assert result["streams"][stream_name("drill", "STATE_spoke-work")]["last_seq"] == 1
    assert "private payload" not in json.dumps(result)
    assert set(commands) <= {"scan", "get", "hgetall", "smembers", "ping", "type"}
    assert redis.dump(f"{INBOX}:item:mail-one") == before
    assert (
        compare(
            result,
            capture(
                url,
                redis,
                [{"id": "task-one", "state": "claimed", "claimed_by": "engineer-one", "claim_generation": 1}],
            ),
        )["lost"]
        == []
    )


@pytest.mark.parametrize("fault", ["lost", "duplicate", "dead"])
def test_planted_faults_fail_comparison_and_cli(
    live: tuple[NatsBus, Any, str], tmp_path: Path, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    bus, redis, url = live
    seed(bus, redis)
    before = capture(url, redis)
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
    after = capture(url, redis)
    result = compare(before, after)
    field = {"lost": "lost", "duplicate": "duplicates", "dead": "dead_grew"}[fault]
    assert result[field]
    first, last = tmp_path / "before.json", tmp_path / "after.json"
    first.write_text(json.dumps(before))
    last.write_text(json.dumps(after))
    assert main(["compare", str(first), str(last)]) == 1
    assert json.loads(capsys.readouterr().out)[field] == result[field]


def test_terminal_evidence_and_new_claim_generation_are_classified(live: tuple[NatsBus, Any, str]) -> None:
    bus, redis, url = live
    seed(bus, redis)
    original = [{"id": "task-one", "state": "claimed", "claimed_by": "engineer-one", "claim_generation": 1}]
    before = capture(url, redis, original)
    redis.hset(f"{INBOX}:item:mail-one", "state", "done")
    redis.set(f"{PREFIX}:drill:claim:task-one", "engineer-two")
    redis.set(f"{PREFIX}:drill:claim:task-one:generation", "2")
    after = capture(
        url, redis, [{"id": "task-one", "state": "claimed", "claimed_by": "engineer-two", "claim_generation": 2}]
    )
    result = compare(before, after)
    assert any(row["kind"] == "inbox" for row in result["settled"])
    assert any(row["kind"] == "task" for row in result["reclaimed"])
    assert any(row["kind"] == "spoke-work" for row in result["present"])
    assert result["lost"] == result["duplicates"] == result["dead_grew"] == []
    done = capture(url, redis, [{"id": "task-one", "state": "done", "done": True}])
    assert any(row["kind"] == "task" for row in compare(before, done)["settled"])


def test_start_revisions_and_dead_payload_parts_are_not_duplicates(live: tuple[NatsBus, Any, str]) -> None:
    bus, redis, url = live
    scoped = bus.for_swarm("drill")
    started = event("execution.started", "execution-one", name="engineer-one", generation=1, hive="hive-one")
    value = json.dumps(started.to_dict()).encode()
    store = scoped.state("execution-starts")
    revision = store.create("start-one", value)
    store.update("start-one", value, revision)
    scoped.events.publish(subject("drill", "execution", "started"), started)
    before = capture(url, redis)
    part = event("dead_payload_chunk", "part-one")
    scoped.dead.publish(subject("drill", "dead", "parts"), part)
    result = compare(before, capture(url, redis))
    assert result["duplicates"] == result["dead_grew"] == []


def test_snapshot_does_not_skip_records_after_deleted_sequences(live: tuple[NatsBus, Any, str]) -> None:
    bus, redis, url = live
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
    rows = capture(url, redis)["work"]
    assert {row["key"] for row in rows if row["kind"] == "spoke-work"} == {"first", "last"}


def test_missing_sources_and_incompatible_snapshots_fail(live: tuple[NatsBus, Any, str]) -> None:
    _, redis, url = live
    with patch.object(redis, "scan_iter", side_effect=RuntimeError("Redis unreadable")):
        with pytest.raises(RuntimeError, match="Redis unreadable"):
            capture(url, redis)
    with pytest.raises(ValueError, match="version"):
        compare({"version": 2}, {"version": 1})


def test_published_start_and_exit_are_evidence_after_state_loss(live: tuple[NatsBus, Any, str]) -> None:
    from scripts.hive.execution_events import started

    bus, redis, url = live
    initial = event("execution.started", "execution-one", name="engineer-one", generation=1, hive="hive-one")
    started(cast(Any, bus), initial)
    before = capture(url, redis)

    async def purge() -> None:
        nc = await nats.connect(url)
        try:
            await nc.jetstream().purge_stream(stream_name("drill", "STATE_execution-starts"))
        finally:
            await nc.close()

    asyncio.run(purge())
    retained = compare(before, capture(url, redis))
    assert retained["lost"] == []
    assert any(row["kind"] == "execution-starts" for row in retained["present"])
    exited = event("execution.exited", "execution-one", name="engineer-one", generation=1)
    bus.for_swarm("drill").events.publish(subject("drill", "execution", "exited"), exited)
    assert any(row["kind"] == "execution-starts" for row in compare(before, capture(url, redis))["settled"])


def test_snapshot_cli_writes_new_file_and_compare_passes(
    live: tuple[NatsBus, Any, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bus, redis, url = live
    seed(bus, redis)
    first, last = tmp_path / "before.json", tmp_path / "after.json"
    with (
        patch(
            "scripts.drills.work_ledger.BusConfig.from_environ",
            return_value=BusConfig(backend="nats", url=url, scoped=True),
        ),
        patch("scripts.drills.work_ledger.redis_module.Redis.from_url", return_value=redis),
        patch("scripts.drills.work_ledger.ledger.resource", return_value=[]),
    ):
        assert main(["snapshot", "--swarm", "drill", "--out", str(first)]) == 0
        assert main(["snapshot", "--swarm", "drill", "--out", str(last)]) == 0
        with pytest.raises(FileExistsError):
            main(["snapshot", "--swarm", "drill", "--out", str(first)])
    assert main(["compare", str(first), str(last)]) == 0
    assert json.loads(capsys.readouterr().out)["lost"] == []


def test_overwritten_start_cannot_hide_a_duplicate_or_lost_execution(live: tuple[NatsBus, Any, str]) -> None:
    bus, redis, url = live
    store = bus.for_swarm("drill").state("execution-starts")
    first = event("execution.started", "first-execution", name="engineer-one", generation=1)
    revision = store.create("same-generation", first.encode())
    before = capture(url, redis)
    replacement = event("execution.started", "second-execution", name="engineer-one", generation=1)
    store.update("same-generation", replacement.encode(), revision)
    result = compare(before, capture(url, redis))
    assert len(result["lost"]) == 1
    assert len(result["duplicates"]) == 1
