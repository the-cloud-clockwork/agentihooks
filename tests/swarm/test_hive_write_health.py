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
