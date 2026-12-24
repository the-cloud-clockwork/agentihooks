"""The current task of an agent, read from its own row through the execution registry."""

import json
from typing import Any

import pytest

from scripts.swarm.execution import ExecutionRegistry
from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit
SEAT = "eng-1@sw"


@pytest.fixture
def registry() -> ExecutionRegistry:
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    store = RedisStore(redis)
    rows = {
        "at-work": {"task": "t1"},
        "between-tasks": {"task": ""},
        "finished": {"task": "t2", "state": "finished"},
        "ended": {"task": "t3", "state": "ended"},
    }
    for name, row in rows.items():
        redis.hset(store.key("sw", "agents"), name, json.dumps({"name": name, "lane": "eng", "seat": SEAT, **row}))
    return ExecutionRegistry(store)


@pytest.mark.feature("exits-sweep-batch-home")
@pytest.mark.parametrize(
    ("name", "expected"),
    [("at-work", "t1"), ("between-tasks", ""), ("finished", None), ("ended", None), ("absent", None)],
)
def test_the_row_of_an_agent_gives_its_task_until_its_execution_is_over(
    registry: ExecutionRegistry, name: str, expected: str | None
) -> None:
    assert registry.current_task("sw", name) == expected
    assert registry.current_task("sw", name, SEAT) == expected


@pytest.mark.feature("exits-sweep-batch-home")
def test_an_agent_has_no_task_for_a_seat_or_a_swarm_it_is_not_in(registry: ExecutionRegistry) -> None:
    assert registry.current_task("sw", "at-work", "eng-2@sw") is None
    assert registry.current_task("other", "at-work") is None
