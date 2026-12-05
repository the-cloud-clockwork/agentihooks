import asyncio
import json
import os
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, call, patch

import pytest

from scripts.drills import work_ledger
from scripts.events import nats as nats_bus


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("provided", [True, False])
def test_snapshot_joins_only_matching_task_claims_and_preserves_every_source(provided: bool) -> None:
    js, redis = object(), object()
    sources = {
        "swarms": ["drill", "other"],
        "captured_ms": 12345,
        "streams": {"observed": {"messages": 2, "first_seq": 1, "last_seq": 4}},
        "dead": {"observed-dead": {"count": 0, "ids": []}},
        "events": [{"type": "execution.exited", "swarm": "drill", "key": "exec-one", "version": 2}],
    }
    inbox = {"id": "inbox", "kind": "inbox", "swarm": "drill", "key": "mail", "state": "confirmed"}
    claim_rows = [
        {"id": "wrong-key", "kind": "task", "swarm": "drill", "key": "different", "owner": "runner", "generation": 5},
        {
            "id": "wrong-owner",
            "kind": "task",
            "swarm": "drill",
            "key": "task-one",
            "owner": "different",
            "generation": 99,
        },
        {"id": "claim", "kind": "task", "swarm": "drill", "key": "task-one", "owner": "runner", "generation": 7},
    ]
    registry = {
        "drill": [
            {
                "id": "registry-drill",
                "kind": "live-execution",
                "swarm": "drill",
                "key": "one",
                "execution": "exec-one",
                "generation": 2,
                "name": "runner",
                "task": "task-one",
                "state": "working",
            }
        ],
        "other": [
            {
                "id": "registry-other",
                "kind": "live-execution",
                "swarm": "other",
                "key": "two",
                "execution": "exec-two",
                "generation": 3,
                "name": "runner",
                "task": "missing",
                "state": "working",
            }
        ],
    }
    expected_registry = deepcopy(registry)
    expected_registry["drill"][0].update(task_generation=7, state="settled")
    tasks = {"drill": [{"id": "declared-drill"}], "other": [{"id": "declared-other"}]}
    buckets = {"drill": {"known": {"revision": 9}}, "other": {}}
    starts = [{"id": "start-one"}]
    reclaims = {"runner": {"continue_from": "origin/preserved"}}

    def claims(client: Any, swarm: str, rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        assert client is redis
        assert rows == tasks[swarm]
        return (claim_rows, reclaims) if swarm == "drill" else ([], {})

    async def bus(client: Any, store: Any, swarms: list[str] | None) -> dict[str, Any]:
        assert client is js
        assert store is redis
        assert swarms == ["drill", "other"]
        return sources

    with (
        patch.object(work_ledger, "bus_sources", new=AsyncMock(side_effect=bus)),
        patch.object(work_ledger, "state_work", return_value=([], starts, buckets)),
        patch.object(work_ledger, "inbox_work", return_value=[inbox]),
        patch.object(work_ledger, "registry_sources", new=AsyncMock(return_value=registry)) as registry_read,
        patch.object(work_ledger, "redis_tasks", side_effect=claims),
        patch.object(
            work_ledger.ledger, "resource", side_effect=lambda swarm, *args, **kwargs: tasks[swarm]
        ) as resource,
    ):
        result = asyncio.run(
            work_ledger.snapshot(js, redis, swarms=["drill", "other"], tasks=tasks if provided else None)
        )
    registry_read.assert_awaited_once_with(js, redis, ["drill", "other"])
    if provided:
        resource.assert_not_called()
    else:
        assert resource.call_args_list == [
            call("drill", "tasks", collection=True),
            call("other", "tasks", collection=True),
        ]
    expected_records = [inbox, *claim_rows, *expected_registry["drill"], *expected_registry["other"]]
    assert result == {
        "version": 1,
        "captured_ms": 12345,
        "swarms": ["drill", "other"],
        "streams": sources["streams"],
        "buckets": buckets,
        "starts": starts,
        "events": sources["events"],
        "dead": sources["dead"],
        "reclaims": {"drill": reclaims, "other": {}},
        "registry": expected_registry,
        "work": sorted(expected_records, key=lambda row: row["id"]),
    }


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("url", ["nats://read-only", ""])
@pytest.mark.parametrize("failure", [None, "ping", "snapshot"])
def test_live_capture_uses_configured_clients_and_closes_them_on_failures(url: str, failure: str | None) -> None:
    config = SimpleNamespace(url=url, credentials=None)
    js = object()
    nc = SimpleNamespace(jetstream=Mock(return_value=js), close=AsyncMock())
    client = SimpleNamespace(ping=Mock(), close=Mock())
    snapshot = AsyncMock(return_value={"observed": True})
    if failure == "ping":
        client.ping.side_effect = RuntimeError("ping failed")
    if failure == "snapshot":
        snapshot.side_effect = RuntimeError("snapshot failed")

    def redis_url(environment: Any) -> str:
        if environment is not os.environ:
            raise AssertionError("environment reference changed")
        return "redis://localhost/9"

    with (
        patch.object(work_ledger.importlib, "import_module") as load,
        patch.object(work_ledger.BusConfig, "from_environ", return_value=config),
        patch("redis.Redis.from_url", return_value=client) as redis_factory,
        patch.object(work_ledger.store, "redis_url", side_effect=redis_url),
        patch.object(work_ledger.nats, "connect", new=AsyncMock(return_value=nc)) as connect,
        patch.object(work_ledger.nats_bus, "auth_options", return_value={}) as auth,
        patch.object(work_ledger.nats_bus, "connect_options", return_value={"name": "observer"}) as options,
        patch.object(work_ledger, "snapshot", new=snapshot),
    ):
        if failure is None:
            assert asyncio.run(work_ledger.capture_live(["drill"])) == {"observed": True}
        else:
            with pytest.raises(RuntimeError, match=f"^{failure} failed$"):
                asyncio.run(work_ledger.capture_live(["drill"]))
    load.assert_called_once_with("hooks.config")
    redis_factory.assert_called_once_with("redis://localhost/9", decode_responses=True)
    connect.assert_awaited_once_with(url or nats_bus.DEFAULT_URL, name="observer")
    auth.assert_called_once_with(None)
    options.assert_called_once_with(config)
    nc.close.assert_awaited_once_with()
    client.close.assert_called_once_with()
    client.ping.assert_called_once_with()
    if failure != "ping":
        snapshot.assert_awaited_once_with(js, client, swarms=["drill"])
    else:
        snapshot.assert_not_awaited()


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("scope", [[], ["drill"], ["other", "drill"]])
def test_snapshot_cli_writes_sorted_json_once_and_forwards_repeatable_scope(tmp_path: Path, scope: list[str]) -> None:
    output = tmp_path / "snapshot.json"
    argv = ["snapshot", "--out", str(output)]
    for swarm in scope:
        argv.extend(["--swarm", swarm])
    with patch.object(
        work_ledger, "capture_live", new=AsyncMock(return_value={"z": 9, "a": {"b": 2, "a": 1}})
    ) as capture:
        assert work_ledger.main(argv) == 0
        capture.assert_awaited_once_with(scope or None)
        assert output.read_text() == '{\n  "a": {\n    "a": 1,\n    "b": 2\n  },\n  "z": 9\n}\n'
        with pytest.raises(FileExistsError):
            work_ledger.main(argv)
        assert output.read_text() == '{\n  "a": {\n    "a": 1,\n    "b": 2\n  },\n  "z": 9\n}\n'


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("fault", [None, "lost", "duplicates", "dead_grew"])
def test_compare_cli_reads_both_inputs_prints_complete_report_and_fails_each_fault(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fault: str | None
) -> None:
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text('{"source":"before"}')
    after.write_text('{"source":"after"}')
    report: dict[str, Any] = {"lost": [], "duplicates": [], "dead_grew": []}
    if fault:
        report[fault] = [{"identity": "one"}]
    with (
        patch.object(work_ledger, "compare", return_value=report) as compare,
        patch.object(sys, "argv", ["work-ledger", "compare", str(before), str(after)]),
    ):
        assert work_ledger.main() == int(fault is not None)
    compare.assert_called_once_with({"source": "before"}, {"source": "after"})
    output = capsys.readouterr().out
    assert json.loads(output) == report
    if fault is None:
        assert output == '{\n  "dead_grew": [],\n  "duplicates": [],\n  "lost": []\n}\n'


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("argv", [[], ["snapshot"], ["snapshot", "--out"], ["compare"], ["compare", "before"]])
def test_cli_requires_a_command_output_and_both_comparison_inputs(argv: list[str]) -> None:
    with patch.object(work_ledger, "capture_live", new=AsyncMock(return_value={})), pytest.raises(SystemExit) as error:
        work_ledger.main(argv)
    assert error.value.code == 2


@pytest.mark.feature("drill-work-ledger")
def test_cli_help_names_the_read_only_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as error:
        work_ledger.main(["--help"])
    assert error.value.code == 0
    output = capsys.readouterr().out
    assert "Read only live swarm work ledger" in output
    assert "snapshot" in output
    assert "compare" in output
