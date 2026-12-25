"""The fresh session check of the one agent count answers no once one place counts a hive on its own."""

import json
import time
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import one_agent_count
from scripts.hive import cli, headroom, registry
from scripts.swarm import commands, fresh_proof
from scripts.swarm import store as stores
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_ledger.api import hives, monitor

pytestmark = pytest.mark.unit


@pytest.fixture
def report(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, Any]], None]:
    from tests.store_double import StoreDouble

    held: Any = RedisStore(StoreDouble())
    held.create(SwarmConfig("sw", "agentihooks", 1, 1))
    now = int(time.time() * 1000)
    registry.update(held.redis, "box", ["ui=no", "name=hive-jr63"])
    registry.beat(held.redis, "box", {"heartbeat_at": now})
    monkeypatch.setattr(commands, "hive_id", lambda: "elsewhere")
    monkeypatch.setattr(stores, "connect", lambda: held)
    monkeypatch.setattr(cli, "redis_client", lambda: held.redis)

    def write(fields: dict[str, Any]) -> None:
        node = {"cpus": 16, "load5": 2.0, "available_mb": 40_000, "total_mb": 64_000, "pending": 0}
        reading = {**node, "agents": {"claude": 2}, "measured_at": now, **fields}
        held.redis.set(headroom.key("box"), json.dumps(reading))

    return write


@pytest.mark.feature("one-agent-count-per-hive")
def test_the_registered_check_passes_on_a_hive_that_names_its_sessions(
    report: Callable[[dict[str, Any]], None],
) -> None:
    assert fresh_proof.CHECKS["one-agent-count"] is one_agent_count.equal
    report({"sessions": {"claude": ["", "engineer@1"], "codex": []}})
    assert one_agent_count.equal() is True


@pytest.mark.feature("one-agent-count-per-hive")
def test_the_check_fails_while_no_live_hive_names_its_sessions(report: Callable[[dict[str, Any]], None]) -> None:
    report({})
    assert one_agent_count.equal() is False


@pytest.mark.feature("one-agent-count-per-hive")
@pytest.mark.parametrize("place", ["home", "table", "list"])
def test_the_check_fails_once_one_place_counts_on_its_own(report: Callable[[dict[str, Any]], None], place: str) -> None:
    report({"sessions": {"claude": ["", "engineer@1"], "codex": []}})
    own = {
        "home": patch.object(monitor, "seats", lambda *_: [("box", "hive-jr63", {"claude": 1})]),
        "table": patch.object(hives, "view", lambda *_: [{"id": "box", "agents": 1}]),
        "list": patch.object(one_agent_count, "listed", lambda: {"box": 1}),
    }
    with own[place]:
        assert one_agent_count.equal() is False
