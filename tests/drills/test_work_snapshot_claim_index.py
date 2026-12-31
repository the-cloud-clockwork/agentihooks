import asyncio
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from scripts.drills import work_ledger


def capture(claims: list[dict[str, Any]], registry: list[dict[str, Any]]) -> dict[str, Any]:
    for row in [*claims, *registry]:
        row["swarm"] = "drill"
    sources = {"swarms": ["drill"], "captured_ms": 12345, "streams": {}, "events": [], "dead": {}}
    with (
        patch.object(work_ledger, "bus_sources", new=AsyncMock(return_value=sources)),
        patch.object(work_ledger, "state_work", return_value=([], [], {})),
        patch.object(work_ledger, "inbox_work", return_value=[]),
        patch.object(work_ledger, "registry_sources", new=AsyncMock(return_value={"drill": registry})),
        patch.object(work_ledger, "redis_tasks", return_value=(claims, {})),
    ):
        return asyncio.run(work_ledger.snapshot(object(), object(), tasks={"drill": []}))


@pytest.mark.feature("drill-snapshot-indexed-claims")
def test_claim_index_preserves_the_first_matching_task_and_owner_and_every_record() -> None:
    claims = [
        {"id": "first", "key": "task", "owner": "runner", "generation": 7},
        {"id": "duplicate", "key": "task", "owner": "runner", "generation": 88},
        {"id": "other-owner", "key": "task", "owner": "other", "generation": 9},
        {"id": "other-task", "key": "other-task", "owner": "runner", "generation": 10},
        {"id": "no-owner", "key": "unowned", "generation": 11},
    ]
    registry = [
        {"id": "match", "task": "task", "name": "runner"},
        {"id": "owner-match", "task": "task", "name": "other"},
        {"id": "task-match", "task": "other-task", "name": "runner"},
        {"id": "unowned-match", "task": "unowned"},
        {"id": "missing", "task": "unknown", "name": "runner", "task_generation": 20},
        {"id": "no-task", "name": "runner"},
    ]
    expected = deepcopy(registry)
    for row in expected:
        row["swarm"] = "drill"
    for row, generation in zip(expected, [7, 9, 10, 11], strict=False):
        row["task_generation"] = generation
    assert capture(claims, registry) == {
        "version": 1,
        "captured_ms": 12345,
        "swarms": ["drill"],
        "streams": {},
        "buckets": {},
        "starts": [],
        "events": [],
        "dead": {},
        "reclaims": {"drill": {}},
        "registry": {"drill": expected},
        "work": sorted([*claims, *expected], key=lambda row: row["id"]),
    }


@pytest.mark.feature("drill-snapshot-indexed-claims")
def test_snapshot_matches_claims_with_linear_key_visits() -> None:
    visits = 0

    class Claim(dict[str, Any]):
        def __getitem__(self, key: str) -> Any:
            nonlocal visits
            visits += int(key == "key")
            return super().__getitem__(key)

    claims: list[dict[str, Any]] = [
        Claim(id=f"claim-{i}", key=f"task-{i}", owner=f"runner-{i}", generation=i) for i in range(128)
    ]
    registry = [{"id": f"registry-{i}", "task": f"task-{i}", "name": f"runner-{i}"} for i in range(128)]
    result = capture(claims, registry)
    assert [row["task_generation"] for row in result["registry"]["drill"]] == list(range(128))
    assert visits <= 2 * len(claims)


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.feature("drill-snapshot-indexed-claims")
def test_backup_names_its_set_and_completion_before_indexing_and_closes_clients(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fails: bool
) -> None:
    path = tmp_path / "20261230T010700Z-records.records.gz"
    path.touch()
    ended_ms = path.stat().st_mtime_ns // 1_000_000
    backup = MagicMock()
    client = MagicMock()
    client.close = AsyncMock()
    config = MagicMock(url="nats://test", credentials=None)
    result = {"version": 1}

    def opening(source: Path, *, index: Path) -> Any:
        assert source == path
        assert index == tmp_path / "index"
        output = capsys.readouterr()
        assert output.out == ""
        assert f"records set {path.name} ended_ms {ended_ms}" in output.err
        return backup

    with (
        patch.object(work_ledger, "RecordsSet", side_effect=opening),
        patch.object(work_ledger.BusConfig, "from_environ", return_value=config),
        patch.object(work_ledger.nats_bus, "auth_options", return_value={}),
        patch.object(work_ledger.nats_bus, "connect_options", return_value={}),
        patch.object(work_ledger.nats, "connect", new=AsyncMock(return_value=client)),
        patch.object(
            work_ledger,
            "snapshot",
            new=AsyncMock(side_effect=RuntimeError("capture failed") if fails else None, return_value=result),
        ) as snapshot,
    ):
        if fails:
            with pytest.raises(RuntimeError, match="capture failed"):
                asyncio.run(work_ledger.capture_backup(path, ["drill"], tmp_path / "index"))
        else:
            assert asyncio.run(work_ledger.capture_backup(path, ["drill"], tmp_path / "index")) == result
    snapshot.assert_awaited_once_with(client.jetstream(), backup, swarms=["drill"], backup=backup)
    client.close.assert_awaited_once_with()
    backup.close.assert_called_once_with()
