from typing import Any

import pytest


@pytest.fixture
def store() -> Any:
    from scripts.swarm.store import RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    result = RedisStore(StoreDouble())
    result.create(SwarmConfig("fixture", "agentihooks", 1, 0))
    return result


@pytest.mark.feature("execution-lookup-keeps-current-and-inline-archive")
def test_execution_row_keeps_current_and_inline_archive_precedence(store: Any) -> None:
    from scripts.swarm import fencing

    doc = {"executions": {"run": {"name": "current"}}, "archive": {"run": {"name": "inline"}}}
    assert fencing.execution_row(store, doc, "run") == {"name": "current"}
    doc["executions"].clear()
    assert fencing.execution_row(store, doc, "run") == {"name": "inline"}
    assert fencing.execution_row(store, doc, "absent") is None


@pytest.mark.feature("execution-lookup-keeps-current-and-inline-archive")
def test_execution_row_does_not_follow_retired_archive_references(store: Any) -> None:
    from scripts.swarm import fencing

    doc = {"executions": {}, "archive": {}, "archive_ref": "retired-chunk"}
    assert fencing.execution_row(store, doc, "absent") is None
