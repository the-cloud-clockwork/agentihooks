"""A work ledger snapshot asks for many records at once, and says how long each step took."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import nats
import pytest

from scripts.drills import work_sources
from scripts.events import nats_batch
from scripts.feature_checks import snapshot_reads_many
from scripts.swarm import fresh_proof
from scripts.swarm.store import PREFIX
from tests.events.nats_server import running

STREAM, ROOT = "STATE", "state."
KEYS = 1_000
HUB = {"user": "hub", "password": "hub", "permissions": {"publish": {"deny": ["$JS.FC.>"]}}}


def on_state(folder: Path, body: Callable[[Any], Awaitable[None]]) -> None:
    """body on a stream of KEYS keys, with a login that may not confirm what a consumer sends, as the hub's may not."""

    async def run(url: str) -> None:
        nc = await nats.connect(url, user="hub", password="hub")
        try:
            js = nc.jetstream()
            await js.add_stream(name=STREAM, subjects=[f"{ROOT}>"], max_msgs_per_subject=64)
            for number in range(KEYS):
                await nc.publish(f"{ROOT}key-{number}", b"old")
            await js.publish(f"{ROOT}key-1", b"new")
            await js.publish(f"{ROOT}key-2", b"", headers={"KV-Operation": "DEL"})
            await js.publish(f"{ROOT}_chunks.page", b"part")
            await body(js)
        finally:
            await nc.close()

    with running(folder / "jetstream", authorization={"users": [HUB]}) as url:
        asyncio.run(run(url))


@pytest.mark.feature("drill-work-ledger")
def test_many_state_keys_take_few_requests_and_read_the_same(tmp_path: Path) -> None:
    async def body(js: Any) -> None:
        names = [*(f"{ROOT}key-{number}" for number in range(KEYS)), f"{ROOT}_chunks.page"]
        singly = dict(zip(names, await nats_batch.one_by_one(js, STREAM, names), strict=True))
        before = js._nc.stats["out_msgs"]
        found = await work_sources.latest(js, STREAM)
        assert js._nc.stats["out_msgs"] - before < KEYS / 20
        assert {name: (last.data, last.seq) for name, last in found.items()} == {
            name: (last.data, last.seq) for name, last in singly.items() if last is not None
        }
        assert found[f"{ROOT}key-1"].data == b"new"
        assert found[f"{ROOT}key-2"].headers["KV-Operation"] == "DEL"

    on_state(tmp_path, body)


@pytest.mark.feature("drill-work-ledger")
def test_a_state_bucket_takes_one_consumer_however_many_keys_it_holds(tmp_path: Path) -> None:
    """The servers make consumers one after the other for everybody, so many of them hold up the tick."""

    async def body(js: Any) -> None:
        with patch.object(js._nc, "request", wraps=js._nc.request) as request:
            found = await work_sources.latest(js, STREAM)
        created = [
            json.loads(asked.args[1])["config"]
            for asked in request.call_args_list
            if ".CONSUMER.CREATE." in asked.args[0]
        ]
        assert len(found) == KEYS + 1
        assert [config["filter_subjects"] for config in created] == [[f"{ROOT}>"]]
        assert created[0]["rate_limit_bps"] == work_sources.RATE * 8

    on_state(tmp_path, body)


@pytest.mark.feature("drill-work-ledger")
def test_a_key_deleted_during_a_read_of_many_is_left_out(tmp_path: Path) -> None:
    async def body(js: Any) -> None:
        listed = work_sources.listed

        async def ending(*args: Any) -> Any:
            found = await listed(*args)
            await js.purge_stream(STREAM, subject=f"{ROOT}key-7")
            return found

        with patch.object(work_sources, "listed", new=ending):
            found = await work_sources.latest(js, STREAM)
        assert len(found) == KEYS
        assert f"{ROOT}key-7" not in found

    on_state(tmp_path, body)


@pytest.mark.unit
@pytest.mark.feature("drill-work-ledger")
def test_a_listed_key_that_a_read_of_many_never_answers_fails_the_capture() -> None:
    names = {f"{ROOT}key-{number}": 1 for number in range(KEYS)}
    lost = f"{ROOT}key-7"

    async def many(js: Any, stream: str, subjects: list[str], rate: int) -> dict[str, nats_batch.Last]:
        return {name: nats_batch.Last(b"value", {}, 1) for name in subjects if name != lost}

    async def singly(js: Any, stream: str, subjects: list[str]) -> list[nats_batch.Last | None]:
        return [None if name == lost else nats_batch.Last(b"value", {}, 1) for name in subjects]

    with (
        patch.object(work_sources, "listed", new=AsyncMock(return_value=(names, 1))),
        patch.object(nats_batch, "last_per_subject", new=many),
        patch.object(nats_batch, "one_by_one", new=singly),
        pytest.raises(RuntimeError, match="^NATS stream lost 1 listed keys during capture: STATE$"),
    ):
        asyncio.run(work_sources.latest(object(), STREAM))


@pytest.mark.unit
@pytest.mark.feature("drill-work-ledger")
def test_one_failed_run_of_many_fails_the_capture_with_its_own_error() -> None:
    names = {f"{ROOT}key-{number}": 1 for number in range(KEYS)}

    async def many(js: Any, stream: str, subjects: list[str], rate: int) -> dict[str, nats_batch.Last]:
        if f"{ROOT}key-700" in subjects:
            raise TimeoutError("no answer")
        return {name: nats_batch.Last(b"value", {}, 1) for name in subjects}

    with (
        patch.object(work_sources, "listed", new=AsyncMock(return_value=(names, 1))),
        patch.object(nats_batch, "last_per_subject", new=many),
        pytest.raises(work_sources.Unreadable, match="^the state could not be read: TimeoutError: no answer$"),
        work_sources.reading("state"),
    ):
        asyncio.run(work_sources.latest(object(), STREAM))


@pytest.mark.unit
@pytest.mark.feature("drill-work-ledger")
def test_claims_are_read_in_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(work_sources, "ROW_BATCH", 2)
    redis: Any = StoreDouble()
    for number in range(5):
        redis.set(f"{PREFIX}:drill:claim:task-{number}", f"engineer-{number}")
        redis.set(f"{PREFIX}:drill:claim:task-{number}:generation", str(number))
    with (
        patch.object(redis, "get", side_effect=AssertionError("one request for one claim")),
        patch.object(redis, "pipeline", wraps=redis.pipeline) as pipeline,
    ):
        records, _ = work_sources.redis_tasks(redis, "drill", [])
    assert [(row["key"], row["owner"], row["generation"]) for row in records] == [
        (f"task-{number}", f"engineer-{number}", number) for number in range(5)
    ]
    assert pipeline.call_count == 3


@pytest.mark.unit
@pytest.mark.feature("drill-work-ledger")
def test_a_step_says_when_it_starts_and_how_long_it_took_also_when_it_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with work_sources.reading("first source"):
        assert capsys.readouterr().err == "first source: started\n"
    with pytest.raises(RuntimeError, match="^the second source could not be read: ValueError: gone$"):
        with work_sources.reading("second source"):
            raise ValueError("gone")
    said = capsys.readouterr()
    assert said.out == ""
    first, started, second = said.err.splitlines()
    assert started == "second source: started"
    assert re.fullmatch(r"first source: \d+\.\d s, \d+\.\d s of processor", first)
    assert re.fullmatch(r"second source: \d+\.\d s, \d+\.\d s of processor", second)


@pytest.mark.unit
@pytest.mark.feature("drill-work-ledger")
def test_the_session_check_passes_and_fails_once_a_read_asks_for_each_record(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["snapshot-reads-many"] is snapshot_reads_many.told
    assert snapshot_reads_many.told() is True
    monkeypatch.setattr(nats_batch, "READERS", snapshot_reads_many.KEYS)
    assert snapshot_reads_many.told() is False
