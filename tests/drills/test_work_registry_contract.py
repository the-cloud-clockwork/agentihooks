import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, call, patch

import pytest
from nats.js.errors import KeyNotFoundError

from scripts.drills.work_registry import legacy_registry, registry_sources, registry_work
from scripts.swarm import fencing
from scripts.swarm.store import PREFIX
from tests.drills.test_work_sources_contract import expected_work


@pytest.mark.feature("drill-work-ledger")
def test_legacy_registry_reads_only_execution_and_archive_hashes() -> None:
    values = {
        f"{PREFIX}:drill:{part}": {"one": json.dumps({"state": section})} for section, part in fencing.HASHES.items()
    }
    redis = SimpleNamespace(hgetall=Mock(side_effect=lambda key: values[key]))
    assert legacy_registry(redis, "drill") == {
        "executions": {"one": {"state": "executions"}},
        "archive": {"one": {"state": "archive"}},
    }
    assert redis.hgetall.call_args_list == [
        call(f"{PREFIX}:drill:{part}")
        for section, part in fencing.HASHES.items()
        if section in {"executions", "archive"}
    ]


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("state", ["working", "ended", "finished"])
@pytest.mark.parametrize("explicit", [True, False])
def test_registry_record_identity_uses_execution_generation_and_terminal_state(state: str, explicit: bool) -> None:
    raw: dict[str, Any] = {
        "generation": 3,
        "state": state,
        "name": "one",
        "task": "task-one",
        "input_prompt": "private",
    }
    if explicit:
        raw["execution_id"] = "execution-one"
    execution = "execution-one" if explicit else "stored-key"
    expected = expected_work(
        "live-execution",
        json.dumps([execution, 3]),
        {
            "generation": 3,
            "state": "settled" if state in {"ended", "finished"} else "working",
            "name": "one",
            "task": "task-one",
            "execution": execution,
        },
    )
    assert registry_work("drill", {"stored-key": raw}) == [expected]


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("retired_reference", [False, True])
@pytest.mark.parametrize(
    ("backend", "layout"),
    [("redis", "document"), ("redis", "legacy"), ("redis", "records"), ("bus", "document"), ("bus", "legacy")],
)
def test_registry_sources_observe_each_backend_without_creating_state(
    backend: str, layout: str, retired_reference: bool
) -> None:
    live = {"execution_id": "one", "generation": 2, "state": "working", "name": "runner", "input_prompt": "private"}
    old = {"execution_id": "old", "generation": 1, "state": "ended", "name": "runner", "input_prompt": "private"}
    document = {
        "executions": {"one": live},
        "archive": {"one": {**live, "state": "ended"}, "old": old},
        "archive_ref": "retired-chunk" if retired_reference else "",
    }
    documents = {}
    if layout != "legacy":
        documents.update({"drill": document, "other": document})

    def redis_read(key: str) -> Any:
        return SimpleNamespace(value=json.dumps(documents[key]).encode()) if key in documents else None

    async def bus_read(key: str) -> Any:
        if key not in documents:
            raise KeyNotFoundError
        return SimpleNamespace(value=json.dumps(documents[key]).encode())

    states = SimpleNamespace(get=Mock(side_effect=redis_read))
    kv = SimpleNamespace(get=AsyncMock(side_effect=bus_read))
    js = SimpleNamespace(key_value=AsyncMock(return_value=kv))
    port = SimpleNamespace(
        layout=Mock(return_value=fencing.RECORDS if layout == "records" else "legacy"),
        sections=Mock(
            return_value={
                "executions": {"one": SimpleNamespace(value=live)},
                "archive": {"old": SimpleNamespace(value=old)},
            }
        ),
    )
    redis = object()
    with (
        patch("scripts.drills.work_registry.state.backend", return_value=backend),
        patch("scripts.drills.work_registry.RedisStateStore", return_value=states) as store,
        patch("scripts.drills.work_registry.RedisRecords", return_value=port),
        patch("scripts.drills.work_registry.legacy_registry", return_value=document) as legacy,
    ):
        result = asyncio.run(registry_sources(js, redis, ["drill", "other"]))
    expected: dict[str, list[dict[str, Any]]] = {}
    for swarm in ("drill", "other"):
        expected[swarm] = [
            expected_work(
                "live-execution",
                json.dumps(["old", 1]),
                {"generation": 1, "state": "settled", "name": "runner", "execution": "old"},
                swarm,
            ),
            expected_work(
                "live-execution",
                json.dumps(["one", 2]),
                {"generation": 2, "state": "working", "name": "runner", "execution": "one"},
                swarm,
            ),
        ]
    assert result == expected
    store.assert_called_once_with(redis, fencing.BUCKET)
    if backend == "bus":
        js.key_value.assert_awaited_once_with(fencing.BUCKET)
        states.get.assert_not_called()
        assert kv.get.await_args_list == [call("drill"), call("other")]
    else:
        js.key_value.assert_not_awaited()
        kv.get.assert_not_awaited()
        if layout == "records":
            states.get.assert_not_called()
            assert port.sections.call_args_list == [
                call(swarm, ("executions", "archive")) for swarm in ("drill", "other")
            ]
        else:
            assert states.get.call_args_list == [call("drill"), call("other")]
    if layout == "legacy":
        assert legacy.call_args_list == [call(redis, "drill"), call(redis, "other")]
    else:
        legacy.assert_not_called()
