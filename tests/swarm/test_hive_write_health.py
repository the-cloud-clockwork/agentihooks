from typing import Any

import pytest

from scripts.hive import registry
from scripts.swarm import status
from tests.swarm.test_commands import store

__all__ = ["store"]


@pytest.mark.feature("hive-daemon-survives-refused-write")
def test_persistent_hive_write_failure_reaches_swarm_status(store: Any) -> None:
    registry.register(store.redis, "member", "worker", [])
    registry.beat(
        store.redis,
        "member",
        {
            "heartbeat_at": status.now_ms(),
            "daemon_write_failures": [{"step": "timer", "error": "refused scheduler revision", "count": 3}],
        },
    )
    found = status.findings(store, "sw", store.config("sw"), [], [])
    matching = [row for row in found if row["kind"] == "daemon write failure"]
    assert len(matching) == 1
    assert matching[0]["subject"] == "member/timer"
    assert matching[0]["evidence"] == ["refused scheduler revision"]


@pytest.mark.feature("hive-link-health")
def test_three_slow_beats_raise_one_link_finding_and_a_fast_beat_clears_it(
    store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from scripts.swarm import ledger_events

    at = status.now_ms()
    monkeypatch.setattr(status, "now_ms", lambda: at)
    registry.register(store.redis, "member", "worker", [])

    def sample(elapsed: float) -> list[dict[str, Any]]:
        registry.beat(store.redis, "member", {"heartbeat_at": at, "link_rtt_ms": elapsed})
        return [
            row for row in status.findings(store, "sw", store.config("sw"), [], []) if row["kind"] == "slow hive link"
        ]

    assert sample(150) == []
    assert sample(150) == []
    registry.beat(store.redis, "member", {"daemon_write_failures": []})
    found = sample(150)
    assert len(found) == 1
    assert found[0]["subject"] == "member"
    assert found[0]["evidence"] == ["last Redis ping took 150 ms"]
    inbox = Mock()
    ledger_events.findings_pass(inbox, store, "sw", found)
    ledger_events.findings_pass(inbox, store, "sw", found)
    assert inbox.send.call_count == 1
    assert "slow hive link rose from 0 to 1" in inbox.send.call_args.args[2]
    assert sample(100) == []
    assert sample(101) == []


@pytest.mark.feature("hive-link-health")
def test_late_beats_and_slow_links_count_once_until_the_quiet_window() -> None:
    from scripts.swarm.health import slow_links

    now = 10_000_000
    hive = {"id": "member", "name": "worker", "heartbeat_at": now - 30_000}
    assert slow_links.findings([hive], now) == []
    assert slow_links.findings([{**hive, "heartbeat_at": 0}], now) == []
    late = {**hive, "heartbeat_at": now - 31_000}
    assert [row.subject for row in slow_links.findings([late], now)] == ["member"]
    both = {**late, "link_rtt_ms": 150, "link_slow_beats": 3}
    assert len(slow_links.findings([both], now)) == 1
    assert slow_links.findings([{**both, "ephemeral": "yes"}], now) == []
    assert slow_links.findings([{**both, "heartbeat_at": now - registry.QUIET_MS - 1}], now) == []
    touched = {**hive, "heartbeat_at": now, "beat_at": now - 31_000}
    assert slow_links.findings([touched], now) == []
    assert len(slow_links.findings([{**late, "beat_at": now}], now)) == 1
