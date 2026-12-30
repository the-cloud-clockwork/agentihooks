from __future__ import annotations

import copy
import gzip
import importlib
import io
import json
import os
import zlib
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest

from scripts.drills import work_ledger, work_sources
from scripts.drills.work_compare import compare_snapshots
from scripts.events.record_names import BUCKET
from scripts.inbox.record_layout import head_of, parts_root
from tests.drills.test_work_compare_contract import saved, started, work_row

pytestmark = pytest.mark.feature("drill-work-ledger")


def frame(head: dict[str, Any], body: bytes = b"") -> bytes:
    return json.dumps({**head, "n": len(body)}).encode() + b"\n" + body


def record(key: str, value: dict[str, Any], sequence: int = 1, *, compressed: bool = False) -> bytes:
    body = json.dumps(value).encode()
    if compressed:
        body = b"\x00agentihooks-state-zlib:" + zlib.compress(body)
    return frame({"s": f"$KV.{BUCKET}.{head_of(key)}", "q": sequence, "t": "2026-12-30T01:00:00Z", "h": {}}, body)


def made_set(folder: Path, content: bytes, name: str = "20261230T010700Z-records.records.gz") -> Path:
    path = folder / name
    path.write_bytes(
        gzip.compress(frame({"bucket": BUCKET, "config": {}}) + content + frame({"end": BUCKET, "cut": 99}))
    )
    ended = datetime(2026, 12, 30, 1, 25, tzinfo=UTC).timestamp()
    os.utime(path, (ended, ended))
    return path


def timed_snapshot(*, changed: int | None = 50) -> dict[str, Any]:
    result = saved()
    result["observations"] = {
        "records": {"started_ms": 100, "ended_ms": 200},
        "bus": {"started_ms": 300, "ended_ms": 400},
        "ledger:drill": {"started_ms": 410, "ended_ms": 420},
    }
    row = dict[str, Any](id="named-item", kind="inbox", swarm="drill", key="named-item", state="pending")
    if changed is not None:
        row["changed_ms"] = changed
    result["work"] = [row]
    return result


@pytest.mark.feature("drill-work-ledger")
def test_offline_records_decode_latest_compressed_and_split_values_without_mutation(tmp_path: Path) -> None:
    module = importlib.import_module("scripts.drills.work_backups")
    split = "agentihooks:inbox:item:split"
    part = parts_root(split, "generation") + ".aa"
    content = record("plain", {"t": "string", "x": 0, "v": "old"}, 9)
    content += record("plain", {"t": "string", "x": 0, "v": "new"}, 12, compressed=True)
    content += record("plain", {"t": "string", "x": 0, "v": "stale"}, 10)
    content += record("members", {"t": "set", "x": 0, "v": {"one": 1}})
    content += record(split, {"t": "hash", "x": 0, "g": "generation", "n": 1})
    content += frame(
        {"s": f"$KV.{BUCKET}.{part}", "q": 13, "t": "2026-12-30T01:01:00Z", "h": {}},
        json.dumps({"state": "pending"}).encode(),
    )
    path = made_set(tmp_path, content)
    original = path.read_bytes()
    store = module.RecordsSet(path)
    assert store.get("plain") == "new"
    assert store.hgetall(split) == {"state": "pending"}
    assert store.smembers("members") == {"one"}
    assert list(store.scan_iter(match="agentihooks:inbox:*")) == [split]
    assert store.changed_ms(split) == int(datetime(2026, 12, 30, 1, 1, tzinfo=UTC).timestamp() * 1000)
    with store.pipeline(transaction=False) as pipe:
        pipe.get("plain")
        pipe.hgetall(split)
        assert pipe.execute() == ["new", {"state": "pending"}]
    with pytest.raises((AttributeError, ValueError), match="read.only|set"):
        store.set("plain", "changed")
    assert path.read_bytes() == original


@pytest.mark.feature("drill-work-ledger")
def test_records_reader_stops_before_reading_any_login_header_or_body(tmp_path: Path) -> None:
    module = importlib.import_module("scripts.drills.work_backups")
    allowed = frame({"bucket": BUCKET, "config": {}})
    allowed += record("plain", {"t": "string", "x": 0, "v": "safe"})
    allowed += frame({"end": BUCKET, "cut": 1})

    class Guarded(io.BytesIO):
        def readline(self, size: int | None = -1, /) -> bytes:
            if self.tell() >= len(allowed):
                raise AssertionError("login section was read")
            return super().readline(size)

    path = made_set(tmp_path, b"")
    with patch.object(module.gzip, "open", return_value=Guarded(allowed + b"FORBIDDEN LOGIN SECTION")):
        assert module.RecordsSet(path).get("plain") == "safe"


@pytest.mark.parametrize(
    "broken", ["missing_end", "login_first", "short_body", "missing_part", "bad_cut", "missing_cut"]
)
@pytest.mark.feature("drill-work-ledger")
def test_records_reader_refuses_incomplete_or_login_sources(tmp_path: Path, broken: str) -> None:
    module = importlib.import_module("scripts.drills.work_backups")
    content = record("split", {"t": "string", "x": 0, "g": "absent", "n": 2})
    path = made_set(tmp_path, content)
    if broken == "missing_end":
        path.write_bytes(gzip.compress(frame({"bucket": BUCKET, "config": {}}) + content))
    elif broken == "login_first":
        path.write_bytes(gzip.compress(frame({"bucket": "swarm-login-records", "config": {}})))
    elif broken == "short_body":
        path.write_bytes(gzip.compress(frame({"bucket": BUCKET, "config": {}}) + b'{"n":20}\nshort'))
    elif broken in {"bad_cut", "missing_cut"}:
        ending = {"end": BUCKET, **({"cut": 0} if broken == "bad_cut" else {})}
        path.write_bytes(gzip.compress(frame({"bucket": BUCKET, "config": {}}) + content + frame(ending)))
    with pytest.raises(ValueError, match="incomplete|login|part|short|end"):
        store = module.RecordsSet(path)
        store.get("split")


@pytest.mark.feature("drill-work-ledger")
def test_set_selection_uses_completion_before_and_start_after(tmp_path: Path) -> None:
    module = importlib.import_module("scripts.drills.work_backups")
    before = made_set(tmp_path, b"")
    made_set(tmp_path, b"", "20261230T020700Z-short.records.gz")
    made_set(tmp_path, b"", "20261230T020700Z-held.records.gz")
    newer = made_set(tmp_path, b"", "20261230T020700Z-records.records.gz")
    ended = datetime(2026, 12, 30, 2, 25, tzinfo=UTC).timestamp()
    os.utime(newer, (ended, ended))
    boundary = int(datetime(2026, 12, 30, 2, tzinfo=UTC).timestamp() * 1000)
    assert module.select_set(tmp_path, before_ms=boundary) == before
    assert module.select_set(tmp_path, after_ms=boundary) == newer
    with pytest.raises(ValueError, match="set|boundary"):
        module.select_set(tmp_path, before_ms=1)


@pytest.mark.parametrize("changed", [250, None, -1, 999999])
@pytest.mark.feature("drill-work-ledger")
def test_between_readings_or_unknown_time_is_never_lost_or_fine(changed: int | None) -> None:
    before = timed_snapshot(changed=changed)
    after = copy.deepcopy(before)
    after["work"] = []
    result = compare_snapshots(before, after)
    assert result["lost"] == []
    assert result["present"] == []
    assert result["unproven"][0]["key"] == "named-item"
    assert result["unproven"][0]["reason"]


@pytest.mark.feature("drill-work-ledger")
def test_mixed_copy_names_stable_lost_duplicate_and_dead_letter() -> None:
    before = timed_snapshot()
    after = copy.deepcopy(before)
    after["work"] = []
    first, second = started("first"), started("second")
    for row in (first, second):
        row["changed_ms"] = 50
    after["starts"] = [first, second]
    stream = next(iter(after["dead"]))
    after["dead"][stream] = {"count": 1, "ids": ["named-dead"], "changed_ms": {"named-dead": 50}}
    result = compare_snapshots(before, after)
    assert result["lost"][0]["key"] == "named-item"
    assert result["duplicates"][0]["executions"] == [["first", "hive-one"], ["second", "hive-one"]]
    assert result["dead_grew"][0]["new"] == ["named-dead"]
    assert result["unproven"] == []


@pytest.mark.feature("drill-work-ledger")
def test_unknown_start_or_dead_letter_time_is_unproven() -> None:
    before = timed_snapshot()
    after = copy.deepcopy(before)
    after["starts"] = [started("first"), started("second")]
    stream = next(iter(after["dead"]))
    after["dead"][stream] = {"count": 1, "ids": ["unknown-dead"]}
    result = compare_snapshots(before, after)
    assert result["duplicates"] == []
    assert result["dead_grew"] == []
    assert {row["kind"] for row in result["unproven"]} == {"duplicate", "dead-letter"}


@pytest.mark.feature("drill-work-ledger")
def test_mixed_compare_refuses_one_sided_or_invalid_reading_times() -> None:
    before = timed_snapshot()
    after = copy.deepcopy(before)
    del after["observations"]
    with pytest.raises(ValueError, match="observation|mixed|time"):
        compare_snapshots(before, after)
    after = copy.deepcopy(before)
    after["observations"]["bus"]["ended_ms"] = 0
    with pytest.raises(ValueError, match="observation|mixed|time"):
        compare_snapshots(before, after)


@pytest.mark.feature("drill-work-ledger")
def test_unproven_cli_cannot_report_success(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text(json.dumps(timed_snapshot(changed=None)))
    after.write_text(json.dumps(timed_snapshot(changed=None)))
    assert work_ledger.main(["compare", str(before), str(after)]) == 2
    assert json.loads(capsys.readouterr().out)["unproven"][0]["key"] == "named-item"


@pytest.mark.asyncio
@pytest.mark.feature("drill-work-ledger")
async def test_mixed_snapshot_reads_heavy_sources_only_from_the_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = importlib.import_module("scripts.drills.work_backups")
    content = record(f"{work_sources.PREFIX}:drill:agents", {"t": "hash", "x": 0, "v": {"eng": "here"}})
    item = {"id": "backup-item", "state": "pending", "address": "eng", "updated_at": "2026-12-30T01:00:00Z"}
    content += record(f"{work_sources.INBOX}:item:backup-item", {"t": "hash", "x": 0, "v": item})
    store = module.RecordsSet(made_set(tmp_path, content))
    sources = saved()
    sources["all_swarms"] = False

    async def bus(js: Any, redis: Any, swarms: list[str] | None) -> dict[str, Any]:
        assert redis is store
        return sources

    class Forbidden:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"live store touched: {name}")

    monkeypatch.setattr(work_ledger, "bus_sources", bus)
    result = await work_ledger.snapshot(object(), Forbidden(), swarms=["drill"], tasks={"drill": []}, backup=store)
    item_row = next(row for row in result["work"] if row["key"] == "backup-item")
    assert item_row["changed_ms"] > 0
    assert {"records", "bus", "ledger:drill"} <= result["observations"].keys()


@pytest.mark.asyncio
@pytest.mark.feature("drill-work-ledger")
async def test_batch_reads_keep_broker_change_times_without_additional_requests() -> None:
    from scripts.events import nats_batch

    stamp = datetime(2026, 12, 30, 1, tzinfo=UTC)
    expected = int(stamp.timestamp() * 1000)
    message = SimpleNamespace(
        data=b"value", headers={}, metadata=SimpleNamespace(sequence=SimpleNamespace(stream=4), timestamp=stamp)
    )
    assert nats_batch._read(cast(Any, message)).changed_ms == expected

    class Direct:
        async def get_msg(self, stream: str, *, subject: str) -> Any:
            return SimpleNamespace(data=b"value", headers={}, seq=4, time=stamp)

    [found] = await nats_batch.one_by_one(cast(Any, Direct()), "saved", ["key"])
    assert found is not None and found.changed_ms == expected


@pytest.mark.feature("drill-work-ledger")
def test_after_readings_can_prove_new_faults_and_confirm_an_older_unproven_copy() -> None:
    before = timed_snapshot()
    after = copy.deepcopy(before)
    after["observations"] = {
        "records": {"started_ms": 600, "ended_ms": 700},
        "bus": {"started_ms": 800, "ended_ms": 900},
        "ledger:drill": {"started_ms": 910, "ended_ms": 920},
    }
    after["starts"] = [{**started("first"), "changed_ms": 500}, {**started("second"), "changed_ms": 500}]
    stream = next(iter(after["dead"]))
    after["dead"][stream] = {"count": 1, "ids": ["new-dead"], "changed_ms": {"new-dead": 500}}
    result = compare_snapshots(before, after)
    assert result["duplicates"][0]["executions"] == [["first", "hive-one"], ["second", "hive-one"]]
    assert result["dead_grew"][0]["new"] == ["new-dead"]
    uncertain = copy.deepcopy(before)
    uncertain["starts"] = copy.deepcopy(after["starts"])
    assert compare_snapshots(before, uncertain)["unproven"]
    assert compare_snapshots(uncertain, after)["duplicates"]


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("changed", [None, 250])
def test_offered_start_requires_its_own_known_stable_time(changed: int | None) -> None:
    before = timed_snapshot()
    before["work"] = [work_row({"kind": "spoke-pending", "generation": 4, "changed_ms": 50})]
    after = copy.deepcopy(before)
    after["work"] = []
    after["starts"] = [{**started(), "changed_ms": changed}]
    result = compare_snapshots(before, after)
    assert result["present"] == [] and result["settled"] == []
    assert result["unproven"][0]["kind"] == "spoke-pending"


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("claim_time", ["2026-12-30T01:10:00Z", "unknown"])
def test_claim_provenance_includes_backup_owner_and_generation(tmp_path: Path, claim_time: str) -> None:
    module = importlib.import_module("scripts.drills.work_backups")
    key = f"{work_sources.PREFIX}:drill:claim:task-one"
    content = record(key, {"t": "string", "x": 0, "v": "new-owner"})
    content += record(key + ":generation", {"t": "string", "x": 0, "v": "2"})
    content = content.replace(b"2026-12-30T01:00:00Z", claim_time.encode())
    store = module.RecordsSet(made_set(tmp_path, content))
    token = work_sources.TIMESTAMPS.set(True)
    try:
        [row], _ = work_sources.redis_tasks(
            store,
            "drill",
            [
                {
                    "id": "task-one",
                    "state": "claimed",
                    "claimed_by": "old-owner",
                    "claim_generation": 1,
                    "updated_at": "2026-12-30T00:30:00Z",
                }
            ],
        )
    finally:
        work_sources.TIMESTAMPS.reset(token)
    assert row["owner"] == "new-owner" and row["generation"] == 2
    assert row["changed_ms"] == module.milliseconds(claim_time)


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("changed", [None, 250])
def test_exit_normalization_preserves_uncertain_open_work(changed: int | None) -> None:
    before = timed_snapshot()
    before["work"][0].update(kind="live-execution", execution="running", generation=2)
    token = work_sources.TIMESTAMPS.set(True)
    try:
        work_sources.settle_exited(
            before["work"],
            [{"type": "execution.exited", "swarm": "drill", "key": "running", "version": 2, "changed_ms": changed}],
        )
    finally:
        work_sources.TIMESTAMPS.reset(token)
    result = compare_snapshots(before, copy.deepcopy(before))
    assert result["unproven"][0]["key"] == "named-item"
    assert not result["lost"] and not result["settled"]


@pytest.mark.feature("drill-work-ledger")
def test_backup_file_completion_does_not_invent_a_records_cut_clock(tmp_path: Path) -> None:
    module = importlib.import_module("scripts.drills.work_backups")
    store = module.RecordsSet(made_set(tmp_path, record("plain", {"t": "string", "x": 0, "v": "safe"})))
    expected = int(datetime(2026, 12, 30, 1, 7, tzinfo=UTC).timestamp() * 1000)
    assert store.interval["cut_ms"] == expected
    before = timed_snapshot(changed=expected + 180000)
    before["observations"] = {
        "records": store.interval,
        "bus": {"started_ms": expected + 1800000, "ended_ms": expected + 1900000},
        "ledger:drill": {"started_ms": expected + 2000000, "ended_ms": expected + 2100000},
    }
    after = copy.deepcopy(before)
    after["work"] = []
    result = compare_snapshots(before, after)
    assert result["unproven"][0]["key"] == "named-item"
    assert not result["lost"]
