"""The fresh session check of the hooks' agent reads answers no once one of them reads the whole list again."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from hooks.context import hive_join
from scripts.feature_checks import hook_agent_rows
from scripts.gates import claim_stop
from scripts.swarm import fresh_proof
from scripts.swarm import store as swarm_store
from scripts.swarm_v2 import masters

pytestmark = pytest.mark.unit

RUN = hive_join.run


def whole_after_a_tool(payload: dict[str, Any], event: str) -> None:
    swarm_store.connect().agents(hook_agent_rows.SLUG)
    RUN(payload, event)


def whole_before_a_tool(store: Any, slug: str) -> Any:
    return store.agents(slug)


def whole_at_the_stop(store: Any, who: Any, task: dict[str, Any]) -> bool:
    return any(agent.name == who.name for agent in store.agents(who.swarm))


@pytest.mark.feature("hooks-read-own-agent-rows")
@pytest.mark.parametrize(
    ("module", "name", "broken"),
    [
        (hive_join, "run", whole_after_a_tool),
        (masters, "seat_holders", whole_before_a_tool),
        (claim_stop, "parked_by", whole_at_the_stop),
    ],
)
def test_the_check_fails_once_a_hook_reads_the_whole_list(module: Any, name: str, broken: Callable[..., Any]) -> None:
    assert fresh_proof.CHECKS["hooks-read-own-rows"] is hook_agent_rows.by_name
    assert hook_agent_rows.by_name() is True
    with patch.object(module, name, broken):
        assert hook_agent_rows.by_name() is False


@pytest.mark.feature("hooks-read-own-agent-rows")
@pytest.mark.parametrize("silent", ["_after_a_tool", "_before_a_tool", "_stopped"])
def test_the_check_fails_once_a_hook_finds_no_row(silent: str) -> None:
    with patch.object(hook_agent_rows, silent, return_value=None):
        assert hook_agent_rows.by_name() is False
