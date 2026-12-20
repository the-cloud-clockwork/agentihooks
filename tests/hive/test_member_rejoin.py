"""A member daemon whose hive left the index asks the hub to index it again and keeps the settings its record had."""

from collections.abc import MutableMapping
from contextlib import nullcontext
from typing import Any

import pytest

from scripts.hive import cli, daemon, hive_state, purge, registry

pytestmark = pytest.mark.unit

SETTINGS = ["name=swarm-hive-003", "ephemeral=yes", "capabilities=anton", "master-swarms=rig", "max-agents=48"]
CHART = {"name": "swarm-hive-003", "ephemeral": "yes", "capabilities": ["anton"], "master_swarms": ["rig"]}


@pytest.fixture
def redis() -> Any:
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


@pytest.mark.feature("hive-member-rejoins-the-index")
def test_a_beating_member_missing_from_the_index_is_indexed_again_with_its_settings(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The member's next beat after a purge refreshes through the hub and rewrites the settings it held, not defaults."""
    refreshed: list[str] = []

    def refresh(environ: MutableMapping[str, str]) -> str:
        member = environ["AGENTIHOOKS_HIVE_ID"]
        refreshed.append(member)
        hive_state.indexed(redis, member, True)
        return member

    monkeypatch.setattr(
        daemon, "observe", lambda **kwargs: {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    )
    monkeypatch.setattr(daemon, "RESTORE", {})
    monkeypatch.setattr(cli, "refresh_env", refresh)
    monkeypatch.setattr(cli, "refresh_lock", lambda environ: nullcontext())
    registry.update(redis, "machine", SETTINGS)
    hive_state.indexed(redis, "machine", True)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "machine")
    daemon.beat(redis, "machine")
    assert refreshed == []
    purge.forget(redis, "machine")
    assert "machine" not in hive_state.index(redis)
    daemon.beat(redis, "machine")
    assert refreshed == ["machine"]
    assert "machine" in hive_state.index(redis)
    record = registry.show(redis, "machine")
    assert record is not None
    assert {field: record[field] for field in CHART} == CHART
    assert record["max_agents"] == 48
    assert record["heartbeat_at"] > 0
